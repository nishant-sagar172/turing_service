"""Each client's settings (its ``clients`` row) and its centres' master data
(``client_master_data``), kept in memory.

Every worker holds all of them, so a request or a finished call does not read them
from the database. The worker that saves a change uses it at once; a cheap check every
minute notices one saved through another worker. One made by hand in the database is
noticed only if it sets ``updated_at``; otherwise restart. There is no fallback: a
setting a client needs and does not have is an error that names it.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Literal, NamedTuple

from sqlalchemy import extract, func, select

from app.config import get_settings
from app.core.encryption import EncryptionError, decrypt
from app.db.models import Client, ClientMasterData
from app.db.session import get_session_factory

logger = logging.getLogger("turing.client_settings")

_CHECK_SECONDS = 60.0

Secret = Literal[
    "voice_engine_api_key", "analysis_llm_api_key", "google_api_key", "webhook_secret"
]

MasterDataKind = Literal[
    "center_details", "pathways", "task_types", "outcomes", "escalation_types"
]


class SettingMissingError(Exception):
    """A client lacks a setting it needs, or the stored one cannot be read."""


class ClientSettings(NamedTuple):
    config: Client
    # Centre → kind → data.
    centers: dict[uuid.UUID, dict[str, Any]]

    @property
    def customer_id(self) -> str:
        return self.config.slug


_clients: dict[uuid.UUID, ClientSettings] = {}
_version: tuple[Any, ...] | None = None
_checked_at = float("-inf")
_refresh_lock = asyncio.Lock()


async def refresh() -> None:
    """Check for changes now, and reload when there are any."""
    global _clients, _version, _checked_at
    async with get_session_factory()() as session:
        # Sums, not the latest: of two saves at the same moment the later may be seen first.
        row = (
            await session.execute(
                select(
                    func.count(Client.id),
                    func.sum(extract("epoch", Client.updated_at)),
                    select(func.count(ClientMasterData.center_id)).scalar_subquery(),
                    select(
                        func.sum(extract("epoch", ClientMasterData.updated_at))
                    ).scalar_subquery(),
                )
            )
        ).one()
        version = tuple(row)
        if version != _version:
            clients = {
                client.id: ClientSettings(client, {})
                for client in await session.scalars(select(Client))
            }
            for kept in await session.scalars(select(ClientMasterData)):
                if kept.client_id in clients:
                    centers = clients[kept.client_id].centers
                    centers.setdefault(kept.center_id, {})[kept.kind] = kept.data
            _clients = clients
            _version = version
    _checked_at = time.monotonic()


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


async def get(client_id: uuid.UUID) -> Client:
    """The client's settings; not attached to a session, so not to be changed."""
    await _refresh_if_due()
    if client_id not in _clients:
        await refresh()  # added since the last check
    found = _clients.get(client_id)
    if found is None:
        raise SettingMissingError(f"There is no client {client_id}.")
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


def secret(config: Client, name: Secret) -> str | None:
    """The decrypted value, or None when the client has none."""
    stored: str | None = getattr(config, f"{name}_enc")
    if not stored:
        return None
    try:
        return decrypt(stored, get_settings().encryption_key)
    except EncryptionError as exc:
        raise SettingMissingError(
            f"{name} of client '{config.slug}' cannot be read "
            "with this server's ENCRYPTION_KEY. Save it again."
        ) from exc


def required_secret(config: Client, name: Secret) -> str:
    value = secret(config, name)
    if value is None:
        raise SettingMissingError(f"{name} is not set for client '{config.slug}'.")
    return value
