"""Agent catalog sync + per-client enablement.

Keeps ``agent_catalog`` as a local, queryable mirror of the voice engine's
agent list so client-scoped agent listing never has to call the engine live.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, NamedTuple, cast

from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.voice_engine import VoiceEngineClient
from app.db.models import AgentCatalog, Client
from app.services import calling_hours
from app.services.voice_engines import VoiceEngines

logger = logging.getLogger("turing.agent_sync")


class ClientAgent(NamedTuple):
    """One of a client's agents (``clients.agents``)."""

    voice_agent_id: str
    enabled: bool
    display_name: str | None
    variable_overrides: dict[str, Any] | None


async def sync_catalog(
    session: AsyncSession, voice_engines: VoiceEngines
) -> dict[str, Any]:
    """Refresh ``agent_catalog`` from every client's voice-engine account."""
    accounts = await voice_engines.read_accounts(session, VoiceEngineClient.list_agents)
    if accounts.error is not None and not accounts.answers:
        raise accounts.error
    snapshots: dict[str, tuple[str, dict[str, Any]]] = {}
    unanswered: set[str] = set()
    for account_id, agents in accounts.answers:
        found = {
            str(item["id"]): (account_id, cast(dict[str, Any], item))
            for item in (agents if isinstance(agents, list) else [])
            if isinstance(item, dict) and item.get("id")
        }
        if not found:
            # Taking this as "every agent is gone" would block the clients' campaigns.
            logger.warning("Voice engine returned no agents for %s", account_id)
            unanswered.add(account_id)
        snapshots.update(found)
    if not snapshots:
        return {"synced": 0, "removed": 0, "not_read": accounts.not_read}
    read_ids = {account_id for account_id, _ in accounts.answers} - unanswered
    all_read = not accounts.not_read and not unanswered

    now = datetime.now(timezone.utc)
    result = await session.execute(select(AgentCatalog))
    rows = {row.voice_agent_id: row for row in result.scalars().all()}
    for voice_agent_id, (account_id, snapshot) in snapshots.items():
        row = rows.get(voice_agent_id)
        if row is None:
            row = AgentCatalog(voice_agent_id=voice_agent_id)
            session.add(row)
        row.voice_account_id = account_id
        row.agent_name = snapshot.get("agent_name")
        row.agent_status = snapshot.get("agent_status")
        calling_hours.note_engine_hours(row, snapshot)
        row.is_present = True

    removed = [
        row
        for voice_agent_id, row in rows.items()
        if row.is_present
        and voice_agent_id not in snapshots
        and (all_read or row.voice_account_id in read_ids)
    ]
    for row in removed:
        row.is_present = False
        row.last_synced_at = now
        logger.warning("Agent removed from voice engine: %s", row.voice_agent_id)

    # Only real changes are saved row by row; the sync time is one statement.
    await session.flush()
    await session.execute(
        update(AgentCatalog)
        .where(AgentCatalog.voice_agent_id.in_(snapshots))
        .values(last_synced_at=now)
        .execution_options(synchronize_session=False)
    )
    await calling_hours.ensure_all(session, voice_engines)
    return {
        "synced": len(snapshots),
        "removed": len(removed),
        "not_read": accounts.not_read,
    }


async def _client_agents(
    session: AsyncSession, client_id: uuid.UUID
) -> list[ClientAgent]:
    agents = await session.scalar(select(Client.agents).where(Client.id == client_id))
    return [
        ClientAgent(
            voice_agent_id,
            bool(agent.get("enabled")),
            agent.get("display_name"),
            agent.get("variable_overrides"),
        )
        for voice_agent_id, agent in (agents or {}).items()
    ]


async def _change_agents(
    session: AsyncSession, client_id: uuid.UUID, changes: dict[str, dict[str, Any]]
) -> None:
    """Change these fields of these agents. The row is held, so that two changes at the
    same moment both stay."""
    client = await session.get_one(
        Client, client_id, with_for_update={"key_share": True}, populate_existing=True
    )
    # A new dict: in-place changes to a JSONB column are not tracked.
    client.agents = client.agents | {
        voice_agent_id: client.agents.get(voice_agent_id, {"enabled": False}) | fields
        for voice_agent_id, fields in changes.items()
    }
    await session.flush()


async def list_client_agents(
    session: AsyncSession, client_id: uuid.UUID
) -> list[tuple[ClientAgent, AgentCatalog]]:
    """A client's enabled + still-present agents, with their catalog row."""
    return [
        (agent, catalog)
        for agent, catalog in await list_client_agent_config(session, client_id)
        if agent.enabled and catalog is not None and catalog.is_present
    ]


async def variables_if_enabled(
    session: AsyncSession, client_id: uuid.UUID, voice_agent_id: str
) -> dict[str, Any]:
    """The client's variable overrides for an agent; refuses one it may not use."""
    agent = Client.agents[voice_agent_id]
    found: dict[str, Any] | None = await session.scalar(
        select(agent)
        .join(AgentCatalog, AgentCatalog.voice_agent_id == voice_agent_id)
        .where(
            Client.id == client_id,
            agent["enabled"].as_boolean(),
            AgentCatalog.is_present.is_(True),
        )
    )
    if found is None:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "agent_not_enabled",
                "message": f"Agent '{voice_agent_id}' is not enabled for this client.",
            },
        )
    overrides = found.get("variable_overrides")
    return overrides if isinstance(overrides, dict) else {}


async def set_client_agents(
    session: AsyncSession,
    client_id: uuid.UUID,
    voice_agent_ids: list[str],
) -> None:
    """Bulk-set a client's enabled agent ids (admin action) — replaces the set."""
    wanted = set(voice_agent_ids)
    known = {agent.voice_agent_id for agent in await _client_agents(session, client_id)}
    await _change_agents(
        session, client_id, {aid: {"enabled": aid in wanted} for aid in known | wanted}
    )


async def list_catalog(
    session: AsyncSession, *, include_missing: bool = True
) -> list[AgentCatalog]:
    """Full agent catalog for the admin surface — not filtered by client."""
    stmt = select(AgentCatalog).order_by(AgentCatalog.agent_name)
    if not include_missing:
        stmt = stmt.where(AgentCatalog.is_present.is_(True))
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def list_client_agent_config(
    session: AsyncSession,
    client_id: uuid.UUID,
) -> list[tuple[ClientAgent, AgentCatalog | None]]:
    """All of a client's agents with their catalog row, by name.

    Returns drifted (catalog-missing) agents too so the admin can see and
    explicitly handle them rather than having them silently disappear.
    """
    agents = {
        agent.voice_agent_id: agent
        for agent in await _client_agents(session, client_id)
    }
    catalog = await session.scalars(
        select(AgentCatalog)
        .where(AgentCatalog.voice_agent_id.in_(agents))
        .order_by(AgentCatalog.agent_name)
    )
    rows: list[tuple[ClientAgent, AgentCatalog | None]] = [
        (agents.pop(row.voice_agent_id), row) for row in catalog
    ]
    return rows + [(agent, None) for agent in agents.values()]


async def unknown_agent_ids(
    session: AsyncSession, client_id: uuid.UUID, voice_agent_ids: list[str]
) -> list[str]:
    """Which of these are not in the catalog, or are in another voice-engine account."""
    if not voice_agent_ids:
        return []
    result = await session.execute(
        select(AgentCatalog.voice_agent_id)
        .join(Client, Client.id == client_id)
        .where(
            or_(
                AgentCatalog.voice_account_id.is_(None),
                Client.voice_account_id.is_(None),
                AgentCatalog.voice_account_id == Client.voice_account_id,
            ),
            AgentCatalog.voice_agent_id.in_(voice_agent_ids),
            AgentCatalog.is_present.is_(True),
        )
    )
    known = {row for (row,) in result.all()}
    return [aid for aid in voice_agent_ids if aid not in known]


async def update_client_agent_config(
    session: AsyncSession,
    client_id: uuid.UUID,
    voice_agent_id: str,
    *,
    display_name: str | None = None,
    variable_overrides: dict[str, Any] | None = None,
) -> None:
    """Set one agent's display_name / variable_overrides for one client."""
    fields = {"display_name": display_name, "variable_overrides": variable_overrides}
    await _change_agents(
        session,
        client_id,
        {voice_agent_id: {k: v for k, v in fields.items() if v is not None}},
    )
