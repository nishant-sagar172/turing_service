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
from datetime import datetime, timedelta, timezone
from typing import Any, cast

from sqlalchemy import (
    String,
    and_,
    case,
    column,
    exists,
    func,
    null,
    or_,
    select,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, joinedload

from app.core.call_status import (
    BATCH_ENDED_EARLY_STATUSES,
    BATCH_ENDED_STATUSES,
    NO_RESULT_REASON,
    TERMINAL_STATUSES,
)
from app.core.csv_utils import CONTACT_COLUMN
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


def coerce_timestamp(raw: Any) -> datetime | None:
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
        "ended_at": coerce_timestamp(payload.get("updated_at")) if ended else None,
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
) -> None:
    """Save a single (non-batch) call, unless a webhook that came first already did."""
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


async def record_batch(
    session: AsyncSession,
    *,
    client_id: uuid.UUID,
    center_id: uuid.UUID,
    agent_id: str,
    from_number: str | None,
    recipients: list[dict[str, Any]],
    calls_per_statement: int,
    workflow_code: str | None = None,
) -> Batch:
    """Save a campaign and a call for each recipient, before the voice engine gets it."""
    batch = Batch(
        id=uuid.uuid4(),
        client_id=client_id,
        center_id=center_id,
        agent_id=agent_id,
        from_number=from_number,
        total_count=len(recipients),
        status="submitting",
        workflow_code=workflow_code,
        # The caller's create-batch response carries its status.
        notified_at=datetime.now(timezone.utc),
    )
    session.add(batch)
    await session.flush()
    for start in range(0, len(recipients), calls_per_statement):
        await session.execute(
            pg_insert(Call).values(
                [
                    {
                        "id": uuid.uuid4(),
                        "client_id": client_id,
                        "batch_id": batch.id,
                        "agent_id": agent_id,
                        "contact_number": str(recipient[CONTACT_COLUMN]).strip(),
                        "patient_id": parse_id(recipient.get(PATIENT_ID_FIELD)),
                        "patient_ref": str(recipient.get("patient_uhid") or "") or None,
                        "client_ref": str(recipient["client_ref"]),
                        "status": "pending",
                    }
                    for recipient in recipients[start : start + calls_per_statement]
                ]
            )
        )
    return batch


async def close_undialled_calls(
    session: AsyncSession, batch: Batch, status: str
) -> None:
    """Finish a campaign's calls the voice engine never started; its next status event
    reports them (``undialled_closed_as``)."""
    closed = await session.execute(
        update(Call)
        .where(
            Call.batch_id == batch.id,
            Call.voice_call_id.is_(None),
            Call.status.notin_(TERMINAL_STATUSES),
        )
        .values(
            status=status,
            hangup_reason=NO_RESULT_REASON if status == "failed" else None,
        )
        .returning(Call.id)
        .execution_options(synchronize_session=False)
    )
    if closed.first() is not None and batch.voice_batch_id is not None:
        batch.notified_at = None
        # Also when it was owed already, so one being sent now does not count for it.
        batch.updated_at = datetime.now(timezone.utc)


async def undialled_closed_as(
    session: AsyncSession, batch: Batch, no_response_hours: int
) -> str | None:
    """How a campaign's calls the voice engine never started ended: "cancelled" or
    "failed"; None while they may still be dialled."""
    statuses = set(
        await session.scalars(
            select(Call.status)
            .where(Call.batch_id == batch.id, Call.voice_call_id.is_(None))
            .distinct()
        )
    )
    if statuses - TERMINAL_STATUSES:
        return None
    if statuses:
        return "cancelled" if "cancelled" in statuses else "failed"
    # Every call was started, or it is older than the saving of calls at the start.
    if batch.status in BATCH_ENDED_EARLY_STATUSES:
        return "cancelled"
    age = datetime.now(timezone.utc) - batch.created_at
    if batch.status in BATCH_ENDED_STATUSES and age > timedelta(
        hours=no_response_hours
    ):
        return "failed"
    return None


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
    """Tenant-scoped lookup, with the call's batch and analysis."""
    result = await session.execute(
        select(Call)
        .options(joinedload(Call.batch), joinedload(Call.analysis))
        .where(Call.client_id == client_id, Call.voice_call_id == voice_call_id)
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


def _new_call(
    payload: dict[str, Any],
    voice_call_id: str,
    client_id: uuid.UUID,
    batch: Batch | None,
) -> dict[str, Any]:
    fields = _call_fields_from_execution(payload)
    if fields["extracted_data"] is None:
        fields["extracted_data"] = null()  # None would be stored as JSON null
    return {
        "id": uuid.uuid4(),
        "client_id": client_id,
        "batch_id": batch.id if batch else None,
        "voice_call_id": voice_call_id,
        "agent_id": str(payload.get("agent_id") or (batch.agent_id if batch else "")),
        "contact_number": extract_contact_number(payload),
        "patient_id": extract_patient_id(payload),
        "patient_ref": extract_patient_ref(payload),
        "client_ref": extract_client_ref(payload),
        **fields,
    }


async def _claim_saved_calls(
    session: AsyncSession, batch: Batch, started: dict[str, str]
) -> None:
    """Give the calls saved with the campaign their execution (client_ref -> its id).

    A second execution for the same recipient (a retry) finds no call left to claim, and
    is saved as a new one.
    """
    if not started:
        return
    incoming = values(
        column("client_ref", String), column("voice_call_id", String), name="incoming"
    ).data(list(started.items()))
    already_saved = (
        select(Call.id)
        .where(
            Call.client_id == batch.client_id,
            Call.voice_call_id == incoming.c.voice_call_id,
        )
        .correlate(incoming)
    )
    waiting = (
        select(Call.id, incoming.c.voice_call_id)
        .join(incoming, incoming.c.client_ref == Call.client_ref)
        .where(
            Call.batch_id == batch.id,
            Call.voice_call_id.is_(None),
            ~exists(already_saved),
        )
        .ext(distinct_on(Call.client_ref))
        .order_by(Call.client_ref, Call.id)
        .subquery()
    )
    await session.execute(
        update(Call)
        .where(Call.id == waiting.c.id, Call.voice_call_id.is_(None))
        .values(
            voice_call_id=waiting.c.voice_call_id,
            status="pending",
            hangup_reason=None,
            notified_at=None,
            created_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )


async def upsert_call_from_execution(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    client_id: uuid.UUID | None = None,
    existing: Call | None = None,
    batch: Batch | None = None,
) -> tuple[Call | None, str | None]:
    """Create/update a Call row from a voice-engine execution payload.

    Returns the call and the status it had before. Idempotent on
    ``voice_call_id``. When the call doesn't exist yet, its tenant is the owning
    batch's or the given ``client_id``. If neither is available, the execution
    cannot be attributed to a tenant and is dropped. ``existing`` and ``batch``
    are the rows the caller has already looked up.
    """
    execution_id = payload.get("id") or payload.get("execution_id")
    if not execution_id:
        return None, None
    execution_id = str(execution_id)

    call = existing or await get_call_by_voice_id_global(session, execution_id)
    if call is None:
        voice_batch_id = extract_voice_batch_id(payload)
        if batch is None and voice_batch_id:
            batch = await get_batch_by_voice_id_global(session, voice_batch_id)
        if batch is not None:
            client_id = batch.client_id
        if client_id is None:
            return None, None
        client_ref = extract_client_ref(payload)
        if batch is not None and client_ref:
            await _claim_saved_calls(session, batch, {client_ref: execution_id})
            call = await get_call_by_voice_id_global(session, execution_id)

    if call is None:
        assert client_id is not None
        # A webhook can race the reconcile poll for the same execution. The loser
        # updates the winner's row below, where a missing value clears nothing.
        call = await session.scalar(
            pg_insert(Call)
            .values(_new_call(payload, execution_id, client_id, batch))
            .on_conflict_do_nothing(constraint="uq_call_client_voice_id")
            .returning(Call)
        )
        if call is not None:
            return call, None
        call = await get_call_by_voice_id_global(session, execution_id)
        if call is None:
            # The winner's row is not visible in this transaction; the next
            # reconcile pass will update it.
            logger.warning(
                "call row for execution %s not visible after upsert", execution_id
            )
            return None, None

    previous_status: str | None = call.status
    fields = _call_fields_from_execution(payload)
    if call.hangup_reason == NO_RESULT_REASON:
        if fields["status"] not in TERMINAL_STATUSES:
            return call, previous_status
        call.hangup_reason = None
        call.notified_at = None
        previous_status = None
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
    return call, previous_status


async def upsert_batch_calls(
    session: AsyncSession, batch: Batch, executions: list[dict[str, Any]]
) -> None:
    """Create/update a batch's calls in one statement; unchanged rows aren't written."""
    rows: dict[str, dict[str, Any]] = {}
    for execution in executions:
        voice_call_id = str(execution.get("id") or execution.get("execution_id"))
        rows[voice_call_id] = _new_call(
            execution, voice_call_id, batch.client_id, batch
        )
    if not rows:
        return
    started = {
        row["client_ref"]: voice_call_id
        for voice_call_id, row in reversed(rows.items())
        if row["client_ref"]
    }
    await _claim_saved_calls(session, batch, started)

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
    # A call closed for want of a result: only its real end reopens it, to be sent.
    given_up = Call.hangup_reason.is_not_distinct_from(NO_RESULT_REASON)
    new_values["hangup_reason"] = case(
        (given_up, insert.excluded.hangup_reason), else_=new_values["hangup_reason"]
    )
    new_values["notified_at"] = case((given_up, null()), else_=Call.notified_at)
    await session.execute(
        insert.on_conflict_do_update(
            constraint="uq_call_client_voice_id",
            set_={**new_values, "updated_at": func.now()},
            where=and_(
                or_(~given_up, insert.excluded.status.in_(TERMINAL_STATUSES)),
                or_(
                    *(
                        getattr(Call, name).is_distinct_from(value)
                        for name, value in new_values.items()
                    )
                ),
            ),
        )
    )
