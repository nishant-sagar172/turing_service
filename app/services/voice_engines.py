"""The voice-engine client of each customer, made from its own key and settings.

Customers may share a voice-engine account or have their own.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple

from sqlalchemy import Text, column, func, literal, select, true, union_all, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.voice_engine import VoiceEngineClient, VoiceEngineError
from app.db.models import AgentCatalog, Client
from app.services import client_settings
from app.services.client_settings import ClientSettings, SettingMissingError

logger = logging.getLogger("turing.voice_engines")

_agent = func.jsonb_each(Client.agents).table_valued(
    column("key", Text), column("value", JSONB), name="agent"
)
# One row for each agent a client may use, with the client's calling hours.
AGENTS_IN_USE = (
    select(
        _agent.c.key.label("voice_agent_id"),
        Client.id.label("client_id"),
        Client.call_start_hour,
        Client.call_end_hour,
    )
    .select_from(Client)
    .join(_agent, true())
    .where(_agent.c.value["enabled"].as_boolean())
    .subquery()
)


class KeyHolders(NamedTuple):
    """The customers that use one voice-engine key."""

    engine: VoiceEngineClient
    clients: list[ClientSettings]

    @property
    def customer_ids(self) -> list[str]:
        return sorted(client.customer_id for client in self.clients)


class AccountItems(NamedTuple):
    """What the voice engine answered for one key."""

    account_id: str
    items: Any


class AccountsRead(NamedTuple):
    answers: list[AccountItems]
    not_read: list[str]  # customer IDs
    error: Exception | None


class VoiceEngines:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        # Few and long-lived: one per key and its time limits. One replaced by a
        # change stays open for the calls still using it.
        self._engines: dict[tuple[str, float, int, float], VoiceEngineClient] = {}

    def for_config(self, config: Client) -> VoiceEngineClient:
        key = (
            client_settings.required_secret(config, "voice_engine_api_key"),
            config.voice_engine_timeout_seconds,
            config.voice_engine_max_attempts,
            config.voice_engine_retry_delay_seconds,
        )
        engine = self._engines.get(key)
        if engine is None:
            api_key, timeout, max_attempts, retry_delay = key
            engine = VoiceEngineClient(
                api_key=api_key,
                base_url=self._settings.voice_engine_base_url,
                timeout=timeout,
                max_attempts=max_attempts,
                retry_delay=retry_delay,
                page_size=self._settings.voice_engine_page_size,
                max_pages=self._settings.voice_engine_max_pages,
            )
            self._engines[key] = engine
        return engine

    async def for_client(self, client_id: uuid.UUID) -> VoiceEngineClient:
        return self.for_config(await client_settings.get(client_id))

    async def key_holders(self) -> tuple[list[KeyHolders], dict[str, str]]:
        """Every distinct key with its customers, and what is wrong for the others."""
        by_key: dict[str, KeyHolders] = {}
        problems: dict[str, str] = {}
        for client in await client_settings.all_clients():
            try:
                api_key = client_settings.required_secret(
                    client.config, "voice_engine_api_key"
                )
            except SettingMissingError as exc:
                problems[client.customer_id] = str(exc)
                continue
            holders = by_key.get(api_key)
            if holders is None:
                holders = KeyHolders(self.for_config(client.config), [])
                by_key[api_key] = holders
            holders.clients.append(client)
        return list(by_key.values()), problems

    async def for_agent(
        self, session: AsyncSession, voice_agent_id: str
    ) -> VoiceEngineClient:
        """The engine an agent is on."""
        client_id = (await agent_clients(session, [voice_agent_id])).get(voice_agent_id)
        if client_id is not None:
            return await self.for_client(client_id)
        holders, _ = await self.key_holders()
        if len(holders) == 1:
            return holders[0].engine
        raise SettingMissingError(
            f"No client's voice engine account is known to have agent "
            f"'{voice_agent_id}'. Sync the agents first."
        )

    async def read_accounts(
        self,
        session: AsyncSession,
        read: Callable[[VoiceEngineClient], Awaitable[Any]],
    ) -> AccountsRead:
        """Ask the voice engine once per key, and note which account each customer is in."""
        holders, problems = await self.key_holders()
        answers: list[AccountItems] = []
        not_read = list(problems)
        error: Exception | None = None
        for customer_id, problem in problems.items():
            logger.error("Voice engine not read for %s: %s", customer_id, problem)
        for holder in holders:
            try:
                account_id = await _account_id(holder.engine)
                items = await read(holder.engine)
            except VoiceEngineError as exc:
                logger.error(
                    "Voice engine not read for %s: %s", holder.customer_ids, exc
                )
                not_read += holder.customer_ids
                error = exc
                continue
            answers.append(AccountItems(account_id, items))
            moved = [
                client.config.id
                for client in holder.clients
                if client.config.voice_account_id != account_id
            ]
            if moved:
                await session.execute(
                    update(Client)
                    .where(Client.id.in_(moved))
                    .values(voice_account_id=account_id)
                )
        return AccountsRead(answers, sorted(not_read), error)

    async def aclose(self) -> None:
        for engine in self._engines.values():
            await engine.aclose()


async def agent_clients(
    session: AsyncSession, voice_agent_ids: list[str]
) -> dict[str, uuid.UUID]:
    """A client whose key reaches each agent: one of its account, else one using it."""
    in_account = (
        select(AgentCatalog.voice_agent_id, Client.id, literal(1))
        .join(Client, Client.voice_account_id == AgentCatalog.voice_account_id)
        .where(AgentCatalog.voice_agent_id.in_(voice_agent_ids))
    )
    using_it = select(
        AGENTS_IN_USE.c.voice_agent_id, AGENTS_IN_USE.c.client_id, literal(0)
    ).where(AGENTS_IN_USE.c.voice_agent_id.in_(voice_agent_ids))
    rows = (await session.execute(union_all(in_account, using_it))).all()
    return {
        voice_agent_id: client_id
        for voice_agent_id, client_id, _ in sorted(rows, key=lambda row: row[2])
    }


async def _account_id(engine: VoiceEngineClient) -> str:
    user = await engine.get_user()
    account_id = user.get("id") if isinstance(user, dict) else None
    if not account_id:
        raise VoiceEngineError("The voice engine did not say whose key this is.")
    return str(account_id)
