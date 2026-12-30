"""Each client's settings (``client_config``) and its centres' master data
(``client_master_data``), kept in memory.

Every worker holds all of them, so a request or a finished call does not read them
from the database. The worker that saves a change uses it at once; a cheap check every
minute notices one saved through another worker, and a full reload now and then notices one made directly in the
database. There is no fallback: a setting a client needs and does not have is an error
that names it.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Literal, NamedTuple

from sqlalchemy import func, select

from app.config import get_settings
from app.core.encryption import EncryptionError, decrypt
from app.db.models import Client, ClientConfig, ClientMasterData
from app.db.session import get_session_factory

logger = logging.getLogger("turing.client_settings")

_CHECK_SECONDS = 60.0
_RELOAD_SECONDS = 600.0

Secret = Literal[
    "voice_engine_api_key", "analysis_llm_api_key", "google_api_key", "webhook_secret"
]

MasterDataKind = Literal[
    "center_details", "pathways", "task_types", "outcomes", "escalation_types"
]


class SettingMissingError(Exception):
    """A client lacks a setting it needs, or the stored one cannot be read."""


class ClientSettings(NamedTuple):
    customer_id: str
    config: ClientConfig
    # Centre → kind → data.
    centers: dict[uuid.UUID, dict[str, Any]]


_clients: dict[uuid.UUID, ClientSettings] = {}
_version: tuple[Any, ...] | None = None
_checked_at = _loaded_at = float("-inf")
_refresh_lock = asyncio.Lock()


async def refresh() -> None:
    """Check for changes now, and reload when there are any or it is time to."""
    global _clients, _version, _checked_at, _loaded_at
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(
                    func.count(ClientConfig.id),
                    func.max(ClientConfig.updated_at),
                    func.max(Client.updated_at),
                    select(func.count(ClientMasterData.center_id)).scalar_subquery(),
                    select(func.max(ClientMasterData.updated_at)).scalar_subquery(),
                ).join(Client, Client.id == ClientConfig.client_id)
            )
        ).one()
        version, now = tuple(row), time.monotonic()
        if version != _version or now - _loaded_at >= _RELOAD_SECONDS:
            rows = await session.execute(
                select(Client.slug, ClientConfig).join(
                    Client, Client.id == ClientConfig.client_id
                )
            )
            clients = {
                config.client_id: ClientSettings(slug, config, {})
                for slug, config in rows.all()
            }
            for kept in await session.scalars(select(ClientMasterData)):
                if kept.client_id in clients:
                    centers = clients[kept.client_id].centers
                    centers.setdefault(kept.center_id, {})[kept.kind] = kept.data
            _clients = clients
            _version, _loaded_at = version, now
    _checked_at = now


async def _refresh_if_due() -> None:
    if time.monotonic() - _checked_at < _CHECK_SECONDS:
        return
    # Waiting here could hold the connection the refreshing task needs.
    if _refresh_lock.locked() and _version is not None:
        return
    async with _refresh_lock:
        if time.monotonic() - _checked_at >= _CHECK_SECONDS:
            await refresh()


async def all_clients() -> list[ClientSettings]:
    await _refresh_if_due()
    return list(_clients.values())


async def get(client_id: uuid.UUID) -> ClientConfig:
    """The client's settings; not attached to a session, so not to be changed."""
    await _refresh_if_due()
    if client_id not in _clients:
        await refresh()  # added since the last check
    found = _clients.get(client_id)
    if found is None:
        raise SettingMissingError(f"Client {client_id} has no settings.")
    return found.config


async def master_data(
    client_id: uuid.UUID, center_id: uuid.UUID, kind: MasterDataKind
) -> Any | None:
    """The centre's data of this kind; None until it is sent. Shared, so not to be
    changed."""
    await _refresh_if_due()
    found = _clients.get(client_id)
    return found.centers.get(center_id, {}).get(kind) if found else None


def customer_id_of(client_id: uuid.UUID) -> str:
    found = _clients.get(client_id)
    return found.customer_id if found else str(client_id)


def secret(config: ClientConfig, name: Secret) -> str | None:
    """The decrypted value, or None when the client has none."""
    stored: str | None = getattr(config, f"{name}_enc")
    if not stored:
        return None
    try:
        return decrypt(stored, get_settings().encryption_key)
    except EncryptionError as exc:
        raise SettingMissingError(
            f"{name} of client '{customer_id_of(config.client_id)}' cannot be read "
            "with this server's ENCRYPTION_KEY. Save it again."
        ) from exc


def required_secret(config: ClientConfig, name: Secret) -> str:
    value = secret(config, name)
    if value is None:
        raise SettingMissingError(
            f"{name} is not set for client '{customer_id_of(config.client_id)}'."
        )
    return value
