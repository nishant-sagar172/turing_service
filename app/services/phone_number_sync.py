"""Phone number catalog sync and per-client assignment.

Mirrors the agent_sync pattern: a local catalog is kept in sync with the voice
engine; operators then assign numbers to clients from that catalog.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, cast

from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.voice_engine import VoiceEngineClient
from app.db.models import ClientConfig, ClientPhoneNumber, PhoneNumberCatalog
from app.services.voice_engines import VoiceEngines

logger = logging.getLogger("turing.phone_number_sync")


async def sync_catalog(
    session: AsyncSession, voice_engines: VoiceEngines
) -> dict[str, Any]:
    """Refresh ``phone_number_catalog`` from every client's voice-engine account."""
    accounts = await voice_engines.read_accounts(
        session, VoiceEngineClient.list_phone_numbers
    )
    if accounts.error is not None and not accounts.answers:
        raise accounts.error
    snapshots: dict[str, tuple[str, dict[str, Any]]] = {}
    unanswered: set[str] = set()
    for account_id, numbers in accounts.answers:
        found = {
            str(item["phone_number"]).strip(): (account_id, cast(dict[str, Any], item))
            for item in (numbers if isinstance(numbers, list) else [])
            if isinstance(item, dict) and str(item.get("phone_number") or "").strip()
        }
        if not found:
            # Taking this as "every number is gone" would hide the clients' numbers.
            logger.warning("Voice engine returned no phone numbers for %s", account_id)
            unanswered.add(account_id)
        snapshots.update(found)
    if not snapshots:
        return {"synced": 0, "removed": 0, "not_read": accounts.not_read}
    read_ids = {account_id for account_id, _ in accounts.answers} - unanswered
    all_read = not accounts.not_read and not unanswered

    now = datetime.now(timezone.utc)
    result = await session.execute(select(PhoneNumberCatalog))
    rows = {row.phone_number: row for row in result.scalars().all()}
    for number, (account_id, snapshot) in snapshots.items():
        row = rows.get(number)
        if row is None:
            row = PhoneNumberCatalog(phone_number=number)
            session.add(row)
        row.voice_account_id = account_id
        renewal_at = snapshot.get("renewal_at")
        row.telephony_provider = snapshot.get("telephony_provider")
        row.rented = snapshot.get("rented")
        row.renewal_at = str(renewal_at) if renewal_at else None
        row.is_present = True

    removed = [
        row
        for number, row in rows.items()
        if row.is_present
        and number not in snapshots
        and (all_read or row.voice_account_id in read_ids)
    ]
    for row in removed:
        row.is_present = False
        row.last_synced_at = now
        logger.warning("Phone number removed from voice engine: %s", row.phone_number)

    # Only real changes are saved row by row; the sync time is one statement.
    await session.flush()
    await session.execute(
        update(PhoneNumberCatalog)
        .where(PhoneNumberCatalog.phone_number.in_(snapshots))
        .values(last_synced_at=now)
        .execution_options(synchronize_session=False)
    )
    return {
        "synced": len(snapshots),
        "removed": len(removed),
        "not_read": accounts.not_read,
    }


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


def _digits(number: str) -> str:
    return "".join(c for c in number if c.isdigit())


async def refuse_unassigned_numbers(
    session: AsyncSession, config: ClientConfig, numbers: list[str]
) -> None:
    """403 when a caller number is neither assigned to the client nor its default."""
    allowed = {_digits(config.default_from_number or "")} - {""}
    if all(_digits(number) in allowed for number in numbers):
        return
    assigned = await get_assigned_numbers(session, config.client_id)
    allowed.update(map(_digits, assigned))
    for number in numbers:
        if _digits(number) not in allowed:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "phone_number_not_assigned",
                    "message": f"Caller number '{number}' is not assigned to this client.",
                },
            )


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
    session: AsyncSession, client_id: uuid.UUID, phone_number_ids: list[uuid.UUID]
) -> list[uuid.UUID]:
    """Which of these are not in the catalog, or are in another voice-engine account."""
    if not phone_number_ids:
        return []
    result = await session.execute(
        select(PhoneNumberCatalog.id)
        .join(ClientConfig, ClientConfig.client_id == client_id)
        .where(
            PhoneNumberCatalog.id.in_(phone_number_ids),
            or_(
                PhoneNumberCatalog.voice_account_id.is_(None),
                ClientConfig.voice_account_id.is_(None),
                PhoneNumberCatalog.voice_account_id == ClientConfig.voice_account_id,
            ),
        )
    )
    known = {row for (row,) in result.all()}
    return [pid for pid in phone_number_ids if pid not in known]
