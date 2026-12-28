"""Phone number catalog sync and per-client assignment.

Mirrors the agent_sync pattern: a local catalog is kept in sync with the voice
engine; operators then assign numbers to clients from that catalog.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.voice_engine import VoiceEngineClient
from app.db.models import ClientPhoneNumber, PhoneNumberCatalog

logger = logging.getLogger("turing.phone_number_sync")


async def sync_catalog(
    session: AsyncSession, client: VoiceEngineClient
) -> dict[str, int]:
    """Refresh ``phone_number_catalog`` from the voice engine."""
    numbers = await client.list_phone_numbers()
    snapshots: dict[str, dict[str, Any]] = {}
    for item in numbers if isinstance(numbers, list) else []:
        if not isinstance(item, dict):
            continue
        item_d = cast(dict[str, Any], item)
        number = str(item_d.get("phone_number") or "").strip()
        if number:
            snapshots[number] = item_d
    if not snapshots:
        # Taking this as "every number is gone" would hide every client's numbers.
        logger.warning("Voice engine returned no phone numbers; catalog left as it is")
        return {"synced": 0, "removed": 0}

    now = datetime.now(timezone.utc)
    result = await session.execute(select(PhoneNumberCatalog))
    rows = {row.phone_number: row for row in result.scalars().all()}
    for number, snapshot in snapshots.items():
        row = rows.get(number)
        if row is None:
            row = PhoneNumberCatalog(phone_number=number)
            session.add(row)
        renewal_at = snapshot.get("renewal_at")
        row.telephony_provider = snapshot.get("telephony_provider")
        row.rented = snapshot.get("rented")
        row.renewal_at = str(renewal_at) if renewal_at else None
        row.is_present = True

    removed = [
        row
        for number, row in rows.items()
        if row.is_present and number not in snapshots
    ]
    for row in removed:
        row.is_present = False
        row.last_synced_at = now
        logger.warning("Phone number removed from voice engine: %s", row.phone_number)

    # Only real changes are saved row by row; the sync time is one statement.
    await session.flush()
    await session.execute(
        update(PhoneNumberCatalog)
        .where(PhoneNumberCatalog.is_present.is_(True))
        .values(last_synced_at=now)
        .execution_options(synchronize_session=False)
    )
    return {"synced": len(snapshots), "removed": len(removed)}


async def list_catalog(session: AsyncSession) -> list[PhoneNumberCatalog]:
    result = await session.execute(
        select(PhoneNumberCatalog).order_by(PhoneNumberCatalog.phone_number)
    )
    return list(result.scalars().all())


async def list_client_phone_numbers(
    session: AsyncSession, client_id: uuid.UUID
) -> list[tuple[ClientPhoneNumber, PhoneNumberCatalog]]:
    """Assigned + present numbers for a client."""
    result = await session.execute(
        select(ClientPhoneNumber, PhoneNumberCatalog)
        .join(
            PhoneNumberCatalog,
            ClientPhoneNumber.phone_number_id == PhoneNumberCatalog.id,
        )
        .where(
            ClientPhoneNumber.client_id == client_id,
            PhoneNumberCatalog.is_present.is_(True),
        )
        .order_by(PhoneNumberCatalog.phone_number)
    )
    return [(a, c) for a, c in result.all()]


async def get_assigned_numbers(
    session: AsyncSession, client_id: uuid.UUID
) -> list[str]:
    """E.164 strings for a client's assigned + present numbers."""
    pairs = await list_client_phone_numbers(session, client_id)
    return [cat.phone_number for _, cat in pairs]


async def set_client_phone_numbers(
    session: AsyncSession, client_id: uuid.UUID, phone_number_ids: list[uuid.UUID]
) -> None:
    """Replace the client's full assignment set."""
    result = await session.execute(
        select(ClientPhoneNumber).where(ClientPhoneNumber.client_id == client_id)
    )
    existing = {row.phone_number_id: row for row in result.scalars().all()}
    wanted = set(phone_number_ids)

    for pid, row in existing.items():
        if pid not in wanted:
            await session.delete(row)

    for pid in wanted - existing.keys():
        session.add(ClientPhoneNumber(client_id=client_id, phone_number_id=pid))

    await session.flush()


async def unknown_phone_number_ids(
    session: AsyncSession, phone_number_ids: list[uuid.UUID]
) -> list[uuid.UUID]:
    if not phone_number_ids:
        return []
    result = await session.execute(
        select(PhoneNumberCatalog.id).where(PhoneNumberCatalog.id.in_(phone_number_ids))
    )
    known = {row for (row,) in result.all()}
    return [pid for pid in phone_number_ids if pid not in known]
