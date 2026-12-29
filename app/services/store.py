"""Persistence helpers for turing's batches/calls tables.

Centralizes the mapping from voice-engine payloads to our rows so the create
routers, the webhook receiver, and the reconcile path all store data
identically.

Isolation (query layer): every client-facing lookup takes ``client_id`` and
filters on it — there is no way to fetch another tenant's row through these
functions. The two ``*_global`` lookups are the sole exception, used only by
the inbound webhook (which authenticates via IP allowlist, not a tenant key,
and must resolve *which* tenant owns an incoming execution before anything
else can be scoped).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, cast

from sqlalchemy import case, func, null, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, joinedload

from app.core.call_status import TERMINAL_STATUSES
from app.db.models import Batch, Call
from app.schemas.ids import PATIENT_ID_FIELD, parse_id

logger = logging.getLogger("turing.store")

# What a list of calls shows; it never includes the transcript.
CALL_LIST_OPTIONS = (
    defer(Call.transcript),
    defer(Call.extracted_data),
    joinedload(Call.analysis),
    joinedload(Call.batch).load_only(Batch.from_number),
)


def _telephony(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("telephony_data")
    if isinstance(data, dict):
        return cast(dict[str, Any], data)
    return {}


def extract_contact_number(payload: dict[str, Any]) -> str | None:
    tel = _telephony(payload)
    return (
        tel.get("to_number")
        or payload.get("user_number")
        or payload.get("recipient_phone_number")
    )


def _recipient_field(payload: dict[str, Any], key: str) -> str | None:
    ctx = payload.get("context_details")
    if isinstance(ctx, dict):
        ctx_d = cast(dict[str, Any], ctx)
        for container in ("recipient_data", "user_data"):
            recipient = ctx_d.get(container)
            if isinstance(recipient, dict):
                value = cast(dict[str, Any], recipient).get(key)
                if value is not None:
                    return str(value)
    return None


def extract_patient_ref(payload: dict[str, Any]) -> str | None:
    return _recipient_field(payload, "patient_uhid")


def extract_client_ref(payload: dict[str, Any]) -> str | None:
    return _recipient_field(payload, "client_ref")


def extract_patient_id(payload: dict[str, Any]) -> uuid.UUID | None:
    return parse_id(_recipient_field(payload, PATIENT_ID_FIELD))


def extract_voice_batch_id(payload: dict[str, Any]) -> str | None:
    batch_run = payload.get("batch_run_details")
    if isinstance(batch_run, dict):
        br = cast(dict[str, Any], batch_run)
        if br.get("batch_id"):
            return str(br["batch_id"])
    if payload.get("batch_id"):
        return str(payload["batch_id"])
    return None


def _coerce_cost(payload: dict[str, Any]) -> float | None:
    """Convert the upstream ``total_cost`` (minor units) to a major-unit float.

    The payload is untrusted vendor input, so the type is checked rather than
    assumed: a string or other non-numeric value must not raise, because this
    mapping runs per-item inside the reconcile loop and one malformed record
    would otherwise abort every remaining call in the pass. ``bool`` is
    rejected explicitly — it is an ``int`` subclass, so ``True / 100`` would
    silently record a cost of 0.01.
    """
    raw = payload.get("total_cost")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        logger.warning(
            "ignoring non-numeric total_cost %r (%s) for execution %s",
            raw,
            type(raw).__name__,
            payload.get("id"),
        )
        return None
    return float(raw) / 100


def _coerce_timestamp(raw: Any) -> datetime | None:
    """Parse an upstream ISO timestamp; a value without an offset is taken as UTC."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        logger.warning("ignoring unparseable execution timestamp %r", raw)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _call_fields_from_execution(payload: dict[str, Any]) -> dict[str, Any]:
    tel = _telephony(payload)
    batch_run = payload.get("batch_run_details")
    batch_run_d = (
        cast(dict[str, Any], batch_run) if isinstance(batch_run, dict) else None
    )
    retry_count = batch_run_d.get("retry_count") if batch_run_d is not None else None
    cost = _coerce_cost(payload)
    status = payload.get("status") or "pending"
    ended = status in TERMINAL_STATUSES
    return {
        "status": status,
        "transcript": payload.get("transcript"),
        "recording_url": tel.get("recording_url"),
        "extracted_data": payload.get("extracted_data"),
        "cost": cost,
        "duration": payload.get("conversation_duration") or tel.get("duration"),
        "hangup_reason": tel.get("hangup_reason") or tel.get("hangup_by"),
        "retry_count": retry_count,
        "voice_created_at": _coerce_timestamp(payload.get("created_at")),
        "ended_at": _coerce_timestamp(payload.get("updated_at")) if ended else None,
    }


async def record_call(
    session: AsyncSession,
    *,
    client_id: uuid.UUID,
    agent_id: str,
    voice_call_id: str,
    contact_number: str | None,
    status: str = "queued",
    from_number: str | None = None,
    workflow_code: str | None = None,
    patient_ref: str | None = None,
    client_ref: str | None = None,
) -> Call:
    """Seed an initial Call row for a single (non-batch) outbound call.

    Idempotent: DO NOTHING on the unique constraint, then re-read so a webhook
    that races the placement response doesn't lose its update.
    """
    await session.execute(
        pg_insert(Call)
        .values(
            client_id=client_id,
            agent_id=agent_id,
            voice_call_id=voice_call_id,
            contact_number=contact_number,
            status=status,
            from_number=from_number,
            workflow_code=workflow_code,
            patient_ref=patient_ref,
            client_ref=client_ref,
        )
        .on_conflict_do_nothing(constraint="uq_call_client_voice_id")
    )
    call = await get_call_by_voice_id(session, client_id, voice_call_id)
    if call is None:
        logger.warning(
            "call row for execution %s not visible after insert", voice_call_id
        )
        raise RuntimeError(f"Call row for {voice_call_id} not visible after insert")
    return call


async def record_batch(
    session: AsyncSession,
    *,
    client_id: uuid.UUID,
    center_id: uuid.UUID,
    agent_id: str,
    from_number: str | None,
    total_count: int,
    voice_batch_id: str | None,
    status: str | None,
    workflow_code: str | None = None,
) -> Batch:
    batch = Batch(
        client_id=client_id,
        center_id=center_id,
        agent_id=agent_id,
        from_number=from_number,
        total_count=total_count,
        voice_batch_id=voice_batch_id,
        status=status or "created",
        workflow_code=workflow_code,
        # The caller's create-batch response already carries this status.
        notified_at=datetime.now(timezone.utc),
    )
    session.add(batch)
    await session.flush()
    return batch


async def get_batch_by_voice_id(
    session: AsyncSession, client_id: uuid.UUID, voice_batch_id: str
) -> Batch | None:
    """Tenant-scoped lookup — the only kind client-facing routes may use."""
    result = await session.execute(
        select(Batch).where(
            Batch.client_id == client_id, Batch.voice_batch_id == voice_batch_id
        )
    )
    return result.scalar_one_or_none()


async def get_call_by_voice_id(
    session: AsyncSession, client_id: uuid.UUID, voice_call_id: str
) -> Call | None:
    """Tenant-scoped lookup — the only kind client-facing routes may use."""
    result = await session.execute(
        select(Call).where(
            Call.client_id == client_id, Call.voice_call_id == voice_call_id
        )
    )
    return result.scalar_one_or_none()


async def get_batch_by_voice_id_global(
    session: AsyncSession, voice_batch_id: str
) -> Batch | None:
    """Unscoped lookup for the inbound webhook, which has no tenant key yet."""
    result = await session.execute(
        select(Batch).where(Batch.voice_batch_id == voice_batch_id)
    )
    return result.scalar_one_or_none()


async def get_call_by_voice_id_global(
    session: AsyncSession, voice_call_id: str
) -> Call | None:
    """Unscoped lookup for the inbound webhook, which has no tenant key yet."""
    result = await session.execute(
        select(Call).where(Call.voice_call_id == voice_call_id)
    )
    return result.scalar_one_or_none()


async def upsert_call_from_execution(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    client_id: uuid.UUID | None = None,
    existing: Call | None = None,
) -> Call | None:
    """Create/update a Call row from a voice-engine execution payload.

    Idempotent on ``voice_call_id``. When the call doesn't exist yet, its
    tenant is either the given ``client_id`` (batch-executions reconcile,
    where the batch is already tenant-verified) or resolved from the owning
    batch (inbound webhook, which knows no tenant in advance). If neither is
    available, the execution cannot be attributed to a tenant and is dropped.
    ``existing`` is the call's row when the caller has already looked it up.
    """
    execution_id = payload.get("id") or payload.get("execution_id")
    if not execution_id:
        return None
    execution_id = str(execution_id)

    call = existing or await get_call_by_voice_id_global(session, execution_id)
    if call is None:
        resolved_client_id = client_id
        batch = None
        voice_batch_id = extract_voice_batch_id(payload)
        if voice_batch_id:
            batch = await get_batch_by_voice_id_global(session, voice_batch_id)
            if batch is not None:
                resolved_client_id = batch.client_id
        if resolved_client_id is None:
            return None

        # Insert-or-nothing, then re-read. Two concurrent deliveries for the same
        # execution (a webhook retry racing the reconcile poll) would both see
        # None above and both INSERT; the loser's IntegrityError would propagate
        # and abort every remaining item in the enclosing reconcile loop.
        #
        # DO NOTHING rather than DO UPDATE on purpose: the field updates below
        # already skip None values, so a sparse later payload cannot null out
        # columns an earlier richer one populated. A DO UPDATE SET built from the
        # raw payload would lose that protection.
        await session.execute(
            pg_insert(Call)
            .values(
                client_id=resolved_client_id,
                voice_call_id=execution_id,
                batch_id=batch.id if batch else None,
                agent_id=str(
                    payload.get("agent_id") or (batch.agent_id if batch else "")
                ),
                contact_number=extract_contact_number(payload),
                patient_id=extract_patient_id(payload),
                patient_ref=extract_patient_ref(payload),
                client_ref=extract_client_ref(payload),
            )
            .on_conflict_do_nothing(constraint="uq_call_client_voice_id")
        )
        call = await get_call_by_voice_id_global(session, execution_id)
        if call is None:
            # Lost the race and the winner's row is not visible in this
            # transaction — safe to skip; the next reconcile pass will update it.
            logger.warning(
                "call row for execution %s not visible after upsert", execution_id
            )
            return None

    fields = _call_fields_from_execution(payload)
    if call.ended_at is not None and call.status == fields["status"]:
        del fields["ended_at"]  # the engine can touch a finished call later
    for field, value in fields.items():
        if value is not None:
            setattr(call, field, value)
    if call.contact_number is None:
        call.contact_number = extract_contact_number(payload)
    if call.patient_id is None:
        call.patient_id = extract_patient_id(payload)
    if call.patient_ref is None:
        call.patient_ref = extract_patient_ref(payload)
    if call.client_ref is None:
        call.client_ref = extract_client_ref(payload)

    await session.flush()
    return call


async def upsert_batch_calls(
    session: AsyncSession, batch: Batch, executions: list[dict[str, Any]]
) -> None:
    """Create/update a batch's calls in one statement; unchanged rows aren't written."""
    rows: dict[str, dict[str, Any]] = {}
    for execution in executions:
        voice_call_id = str(execution.get("id") or execution.get("execution_id"))
        fields = _call_fields_from_execution(execution)
        if fields["extracted_data"] is None:
            fields["extracted_data"] = null()  # None would be stored as JSON null
        rows[voice_call_id] = {
            "id": uuid.uuid4(),
            "client_id": batch.client_id,
            "batch_id": batch.id,
            "voice_call_id": voice_call_id,
            "agent_id": str(execution.get("agent_id") or batch.agent_id),
            "contact_number": extract_contact_number(execution),
            "patient_id": extract_patient_id(execution),
            "patient_ref": extract_patient_ref(execution),
            "client_ref": extract_client_ref(execution),
            **fields,
        }
    if not rows:
        return

    insert = pg_insert(Call).values(list(rows.values()))
    # A missing value never clears one saved earlier; who was called never changes.
    first_wins = {"contact_number", "patient_id", "patient_ref", "client_ref"}
    keep = {"id", "client_id", "batch_id", "voice_call_id", "agent_id"}
    new_values: dict[str, Any] = {}
    for name in next(iter(rows.values())).keys() - keep:
        saved, incoming = getattr(Call, name), insert.excluded[name]
        pair = (saved, incoming) if name in first_wins else (incoming, saved)
        new_values[name] = func.coalesce(*pair)
    # The engine can touch a finished call later; only a new status is a new end.
    new_values["ended_at"] = case(
        (
            Call.status == insert.excluded.status,
            func.coalesce(Call.ended_at, insert.excluded.ended_at),
        ),
        else_=new_values["ended_at"],
    )
    await session.execute(
        insert.on_conflict_do_update(
            constraint="uq_call_client_voice_id",
            set_={**new_values, "updated_at": func.now()},
            where=or_(
                *(
                    getattr(Call, name).is_distinct_from(value)
                    for name, value in new_values.items()
                )
            ),
        )
    )
