"""Lifecycle + persistence for clients (tenants): creation,
approval/rejection/suspension, API key issuance/rotation/revocation, and
per-client config.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import generate_api_key, invalidate_cache
from app.db.models import Batch, Call, Client, ClientApiKey, ClientConfig
from app.transcript_agent.languages import LANGUAGES

_SLUG_RE = re.compile(r"[^a-z0-9]+")

TRANSCRIPT_LANGUAGE_KEY = "transcript_language"


def _slugify(name: str) -> str:
    slug = _SLUG_RE.sub("-", name.strip().lower()).strip("-")
    return slug or uuid.uuid4().hex[:8]


async def get_client_by_name(session: AsyncSession, name: str) -> Client | None:
    result = await session.execute(select(Client).where(Client.name == name))
    return result.scalar_one_or_none()


async def _refuse_taken_customer_id(session: AsyncSession, slug: str) -> None:
    if await session.scalar(select(Client.id).where(Client.slug == slug)) is not None:
        raise ValueError(f"Customer ID '{slug}' already exists.")


async def get_client(session: AsyncSession, client_id: uuid.UUID) -> Client | None:
    return await session.get(Client, client_id)


async def list_clients(
    session: AsyncSession, status: str | None = None
) -> list[Client]:
    stmt = select(Client).order_by(Client.created_at.desc())
    if status:
        stmt = stmt.where(Client.status == status)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def admin_create_client(
    session: AsyncSession,
    *,
    name: str,
    slug: str | None = None,
    contact_email: str | None,
    status: str = "pending",
) -> Client:
    """Admin-side create — raises ValueError if the name or customer ID already exists."""
    if await get_client_by_name(session, name) is not None:
        raise ValueError(f"Client '{name}' already exists.")
    slug = slug or _slugify(name)
    await _refuse_taken_customer_id(session, slug)
    client = Client(
        name=name,
        slug=slug,
        contact_email=contact_email,
        status=status,
        config=ClientConfig(),
    )
    session.add(client)
    await session.flush()
    return client


async def update_client(
    session: AsyncSession,
    client: Client,
    *,
    name: str | None = None,
    slug: str | None = None,
    contact_email: str | None = None,
    clear_email: bool = False,
) -> Client:
    if name is not None and name != client.name:
        if await get_client_by_name(session, name) is not None:
            raise ValueError(f"Client '{name}' already exists.")
        client.name = name
    if slug is not None and slug != client.slug:
        await _refuse_taken_customer_id(session, slug)
        client.slug = slug
        invalidate_cache()
    if clear_email:
        client.contact_email = None
    elif contact_email is not None:
        client.contact_email = contact_email
    await session.flush()
    return client


async def delete_client(session: AsyncSession, client: Client) -> None:
    # Batch and Call FKs have no DB-level cascade — delete them first.
    await session.execute(delete(Call).where(Call.client_id == client.id))
    await session.execute(delete(Batch).where(Batch.client_id == client.id))
    await session.delete(client)
    invalidate_cache()


async def _issue_key(
    session: AsyncSession, client: Client, *, label: str | None
) -> tuple[str, ClientApiKey]:
    raw, prefix, digest = generate_api_key()
    key_row = ClientApiKey(
        client_id=client.id,
        key_hash=digest,
        key_prefix=prefix,
        label=label,
        status="active",
    )
    session.add(key_row)
    await session.flush()
    return raw, key_row


async def approve_client(session: AsyncSession, client: Client) -> tuple[Client, str]:
    """Activate a pending client and mint its first key.

    Returns ``(client, raw_key)`` — the raw key is shown to the caller once.
    """
    client.status = "active"
    client.approved_at = datetime.now(timezone.utc)
    raw_key, _ = await _issue_key(session, client, label="initial")
    return client, raw_key


async def reject_client(client: Client) -> Client:
    client.status = "rejected"
    invalidate_cache()  # same as suspend: the client may have had active keys
    return client


async def suspend_client(client: Client) -> Client:
    client.status = "suspended"
    invalidate_cache()  # simplest correct option: drop the whole key cache
    return client


async def reactivate_client(client: Client) -> Client:
    client.status = "active"
    return client


async def issue_key(
    session: AsyncSession, client: Client, *, label: str | None
) -> tuple[str, ClientApiKey]:
    return await _issue_key(session, client, label=label)


async def get_key(
    session: AsyncSession, client_id: uuid.UUID, key_id: uuid.UUID
) -> ClientApiKey | None:
    result = await session.execute(
        select(ClientApiKey).where(
            ClientApiKey.id == key_id, ClientApiKey.client_id == client_id
        )
    )
    return result.scalar_one_or_none()


async def list_keys(session: AsyncSession, client_id: uuid.UUID) -> list[ClientApiKey]:
    result = await session.execute(
        select(ClientApiKey)
        .where(ClientApiKey.client_id == client_id)
        .order_by(ClientApiKey.created_at.desc())
    )
    return list(result.scalars().all())


def revoke_key(key: ClientApiKey) -> None:
    key.status = "revoked"
    invalidate_cache(key.key_hash)


async def get_client_and_key_count(
    session: AsyncSession, client_id: uuid.UUID
) -> tuple[Client, int] | None:
    active_keys = (
        select(func.count(ClientApiKey.id))
        .where(ClientApiKey.client_id == client_id, ClientApiKey.status == "active")
        .scalar_subquery()
    )
    row = (
        await session.execute(select(Client, active_keys).where(Client.id == client_id))
    ).one_or_none()
    return (row[0], row[1]) if row else None


async def get_config(
    session: AsyncSession, client_id: uuid.UUID
) -> ClientConfig | None:
    result = await session.execute(
        select(ClientConfig).where(ClientConfig.client_id == client_id)
    )
    return result.scalar_one_or_none()


async def get_or_create_config(
    session: AsyncSession, client_id: uuid.UUID
) -> ClientConfig:
    config = await get_config(session, client_id)
    if config is None:
        config = ClientConfig(client_id=client_id)
        session.add(config)
        await session.flush()
    return config


async def update_config(
    session: AsyncSession, config: ClientConfig, **fields: Any
) -> None:
    for key, value in fields.items():
        setattr(
            config, key, value
        )  # None is intentional — explicit null clears the column
    await session.flush()


def get_transcript_language(config: ClientConfig | None) -> str | None:
    language = (config.settings or {}).get(TRANSCRIPT_LANGUAGE_KEY) if config else None
    return language if language in LANGUAGES else None


async def set_transcript_language(
    session: AsyncSession, client_id: uuid.UUID, language: str | None
) -> ClientConfig:
    config = await get_or_create_config(session, client_id)
    # A new dict: in-place changes to a JSONB column are not tracked.
    config.settings = {**(config.settings or {}), TRANSCRIPT_LANGUAGE_KEY: language}
    await session.flush()
    return config
