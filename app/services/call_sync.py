"""Brings calls to completion: status sync, analysis, client notification.

Bolna's ``POST /call`` accepts no ``webhook_url``, so a single call only reaches
``/webhooks/voice`` when its agent has one configured. The polling pass here is
the fallback.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple, cast

from sqlalchemy import ColumnElement, CursorResult, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, joinedload

from app.config import Settings
from app.core.call_status import (
    CONNECTED_STATUSES,
    NO_RESULT_REASON,
    TERMINAL_STATUSES,
)
from app.core.voice_engine import VoiceEngineError
from app.db.locks import try_lock
from app.db.models import Batch, Call, CallAnalysis, Client, ClientConfig
from app.db.session import get_session_factory
from app.services import client_settings, outcome_notifier
from app.services.analysis import (
    STATUS_CLASSIFIER_MODEL,
    AnalysisUnavailable,
    classify_status,
    classify_transcript,
    save_analysis,
    workflow_code_for,
)
from app.services.client_settings import SettingMissingError
from app.services.refined_transcript import schedule_refinement
from app.services.store import undialled_closed_as, upsert_call_from_execution
from app.services.tenants import get_transcript_language
from app.services.voice_engines import VoiceEngines

logger = logging.getLogger("turing.call_sync")

# Bounds concurrent completions (each holds a DB session briefly plus an LLM call
# and an HTTP POST). Sized lazily from Settings on first use; a module-level
# singleton so every entry point shares the one budget.
_completion_semaphore: asyncio.Semaphore | None = None


def _get_completion_semaphore(settings: Settings) -> asyncio.Semaphore:
    global _completion_semaphore
    if _completion_semaphore is None:
        _completion_semaphore = asyncio.Semaphore(settings.completion_concurrency)
    return _completion_semaphore


async def sync_execution(
    session: AsyncSession,
    execution: dict[str, Any],
    client_id: uuid.UUID | None = None,
    *,
    existing: Call | None = None,
    batch: Batch | None = None,
) -> tuple[Call | None, bool]:
    """Upsert an execution; the flag is True only when this update made the call terminal."""
    call, previous_status = await upsert_call_from_execution(
        session, execution, client_id=client_id, existing=existing, batch=batch
    )
    just_finished = (
        call is not None
        and call.status in TERMINAL_STATUSES
        and previous_status not in TERMINAL_STATUSES
    )
    return call, just_finished


def _is_readable(call: Call) -> bool:
    return call.status in CONNECTED_STATUSES and bool(call.transcript)


def _has_status_guess_only(call: Call) -> bool:
    """The transcript arrived after the outcome was guessed from the status."""
    return (
        call.analysis is not None
        and call.analysis.model_used == STATUS_CLASSIFIER_MODEL
        and _is_readable(call)
    )


async def calls_owing_completion(
    session: AsyncSession, client_id: uuid.UUID, voice_call_ids: list[str]
) -> list[uuid.UUID]:
    """Which of these finished calls still need analysing or sending."""
    late_transcript = and_(
        CallAnalysis.model_used == STATUS_CLASSIFIER_MODEL,
        Call.status.in_(CONNECTED_STATUSES),
        func.coalesce(Call.transcript, "") != "",
    )
    result = await session.execute(
        select(Call.id)
        .outerjoin(CallAnalysis, CallAnalysis.call_id == Call.id)
        .where(
            Call.client_id == client_id,
            Call.voice_call_id.in_(voice_call_ids),
            Call.status.in_(TERMINAL_STATUSES),
            or_(Call.notified_at.is_(None), late_transcript),
        )
    )
    return list(result.scalars().all())


async def complete_call(call_id: uuid.UUID, settings: Settings) -> bool:
    """Analyse a finished call, then send its outcome to the client's webhook and
    refine its transcript in the background.

    Safe to call from more than one path or worker for the same call: only the
    lock's holder works on it. ``notified_at`` is set after the client accepts
    the outcome, so anything interrupted is picked up by the recovery pass.
    Returns False when the call still owes its outcome.
    """
    async with (
        _get_completion_semaphore(settings),
        try_lock(f"call:{call_id}") as locked,
    ):
        if not locked:
            return True
        try:
            done = await _analyse_and_send(call_id)
        except Exception:
            logger.exception("Completion failed for call %s", call_id)
            done = False
        if not done:
            # Moves it behind the client's other owed calls.
            await _update_call(call_id, updated_at=datetime.now(timezone.utc))
        return done


async def _update_call(call_id: uuid.UUID, **values: Any) -> None:
    async with get_session_factory()() as session:
        await session.execute(update(Call).where(Call.id == call_id).values(**values))
        await session.commit()


async def _analyse_and_send(call_id: uuid.UUID) -> bool:
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(Call, Client.slug)
                .join(Client, Client.id == Call.client_id)
                .options(joinedload(Call.analysis), joinedload(Call.batch))
                .where(Call.id == call_id)
            )
        ).one_or_none()
    if row is None:
        return True
    call, customer_id = row
    config = await client_settings.get(call.client_id)
    if _is_readable(call) and get_transcript_language(config):
        schedule_refinement(call_id)
    correcting = _has_status_guess_only(call)
    if call.notified_at is not None and not correcting:
        return True

    # No database connection is held while the AI or the client's webhook answers.
    analysis = call.analysis
    given_up = call.hangup_reason == NO_RESULT_REASON
    if (analysis is None or correcting) and not given_up:
        try:
            fields = await _classify(call, config)
        except AnalysisUnavailable:
            held_for = timedelta(hours=config.analysis_hold_hours)
            if call.created_at > datetime.now(timezone.utc) - held_for:
                logger.warning("Call %s held: AI provider unavailable", call_id)
                return False
            fields = None
        if fields is not None:
            async with get_session_factory()() as session:
                analysis = await save_analysis(session, call, analysis, fields)
                if correcting:
                    await session.execute(
                        update(Call).where(Call.id == call_id).values(notified_at=None)
                    )
                await session.commit()

    if not config.webhook_url:
        logger.info("Call %s completed: no webhook configured", call_id)
    else:
        outcome = outcome_notifier.build_outcome(
            call,
            call.batch.voice_batch_id if call.batch else None,
            analysis,
            customer_id=customer_id,
        )
        if not await outcome_notifier.forward_outcome(
            outcome,
            webhook_url=config.webhook_url,
            webhook_secret=client_settings.secret(config, "webhook_secret"),
            timeout_seconds=config.webhook_timeout_seconds,
        ):
            return False
        logger.info("Call %s completed and sent", call_id)
    await _update_call(call_id, notified_at=datetime.now(timezone.utc))
    return True


async def _classify(call: Call, config: ClientConfig) -> dict[str, Any] | None:
    workflow_code = workflow_code_for(
        call, call.batch.workflow_code if call.batch else None, config
    )
    if _is_readable(call):
        return await classify_transcript(call, workflow_code, config)
    return classify_status(call, workflow_code)


async def notify_batch_status(batch_id: uuid.UUID) -> bool:
    """Send a batch's current status to the client's webhook, if still owed.

    Returns False when it still owes one.
    """
    async with try_lock(f"batch:{batch_id}") as locked:
        if not locked:
            return True
        try:
            done = await _send_batch_status(batch_id)
        except Exception:
            logger.exception("Status notification failed for batch %s", batch_id)
            done = False
        if not done:
            await _update_batch(batch_id, updated_at=datetime.now(timezone.utc))
        return done


async def _update_batch(batch_id: uuid.UUID, **values: Any) -> None:
    async with get_session_factory()() as session:
        await session.execute(
            update(Batch).where(Batch.id == batch_id).values(**values)
        )
        await session.commit()


async def _batch_status_sent(batch: Batch, calls_closed_as: str | None) -> None:
    """Record what the client accepted; anything that changed meanwhile stays owed."""
    now = datetime.now(timezone.utc)
    async with get_session_factory()() as session:
        sent = await session.execute(
            update(Batch)
            .where(Batch.id == batch.id, Batch.updated_at == batch.updated_at)
            .values(notified_at=now)
        )
        if cast(CursorResult[Any], sent).rowcount and calls_closed_as:
            await session.execute(
                update(Call)
                .where(
                    Call.batch_id == batch.id,
                    Call.voice_call_id.is_(None),
                    Call.notified_at.is_(None),
                )
                .values(notified_at=now)
            )
        await session.commit()


async def _send_batch_status(batch_id: uuid.UUID) -> bool:
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(Batch, Client.slug)
                .join(Client, Client.id == Batch.client_id)
                .where(Batch.id == batch_id)
            )
        ).one_or_none()
        if row is None:
            return True
        batch, customer_id = row
        if batch.notified_at is not None:
            return True
        config = await client_settings.get(batch.client_id)
        calls_closed_as = await undialled_closed_as(
            session, batch, config.no_response_hours
        )

    if config.webhook_url:
        if not await outcome_notifier.forward_outcome(
            outcome_notifier.build_batch_event(
                batch, customer_id=customer_id, calls_closed_as=calls_closed_as
            ),
            webhook_url=outcome_notifier.batch_event_url(config.webhook_url),
            webhook_secret=client_settings.secret(config, "webhook_secret"),
            timeout_seconds=config.webhook_timeout_seconds,
        ):
            return False
        logger.info("Batch %s status=%s sent", batch.voice_batch_id, batch.status)
    await _batch_status_sent(batch, calls_closed_as)
    return True


class Owed(NamedTuple):
    client_id: uuid.UUID
    row_id: uuid.UUID
    max_failures: int


async def _send_owed(
    owed: Iterable[Owed],
    send: Callable[[uuid.UUID], Awaitable[bool]],
    client_concurrency: int,
) -> int:
    """Send each client's owed items, leaving a client whose webhook keeps failing."""
    by_client: dict[uuid.UUID, list[Owed]] = {}
    for item in owed:
        by_client.setdefault(item.client_id, []).append(item)
    slots = asyncio.Semaphore(client_concurrency)

    async def _send_client(items: list[Owed]) -> int:
        sent = failures = 0
        async with slots:
            for item in items:
                if await send(item.row_id):
                    sent += 1
                    failures = 0
                    continue
                failures += 1
                if failures >= item.max_failures:
                    break
        return sent

    return sum(await asyncio.gather(*map(_send_client, by_client.values())))


async def _owed_per_client(
    session: AsyncSession,
    columns: tuple[
        InstrumentedAttribute[uuid.UUID],
        InstrumentedAttribute[uuid.UUID],
        InstrumentedAttribute[datetime],
    ],
    *conditions: ColumnElement[bool],
) -> list[Owed]:
    """The longest-untouched rows of every client, as many as its settings allow."""
    client_id, row_id, updated_at = columns
    position = func.row_number().over(partition_by=client_id, order_by=updated_at)
    ranked = (
        select(
            client_id.label("client_id"),
            row_id.label("row_id"),
            position.label("position"),
            ClientConfig.webhook_max_failures.label("max_failures"),
            ClientConfig.results_per_pass.label("results_per_pass"),
        )
        .join(ClientConfig, ClientConfig.client_id == client_id)
        .where(*conditions)
        .subquery()
    )
    result = await session.execute(
        select(ranked.c.client_id, ranked.c.row_id, ranked.c.max_failures)
        .where(ranked.c.position <= ranked.c.results_per_pass)
        .order_by(ranked.c.position)
    )
    await session.commit()
    return [Owed(*row) for row in result.all()]


def gives_up(silent_for: timedelta, limit: timedelta, error: Exception | None) -> bool:
    """Past the limit; twice the limit while the voice engine cannot be asked."""
    status = getattr(error, "status_code", None)
    refused = status is not None and 400 <= status < 500 and status != 429
    return silent_for > (limit if error is None or refused else 2 * limit)


async def recover_unnotified_batches(session: AsyncSession, settings: Settings) -> int:
    """Re-drive delivery for batches whose current status was never confirmed sent."""
    owed = await _owed_per_client(
        session,
        (Batch.client_id, Batch.id, Batch.updated_at),
        Batch.notified_at.is_(None),
    )
    return await _send_owed(owed, notify_batch_status, settings.client_concurrency)


async def sync_open_single_calls(
    session: AsyncSession, voice_engines: VoiceEngines, settings: Settings
) -> int:
    """Refresh open single calls from the voice engine; complete the ones that finished,
    and close those without a result for ``client_config.no_response_hours``."""
    open_calls = (
        await session.execute(
            select(Call, ClientConfig.no_response_hours)
            .join(ClientConfig, ClientConfig.client_id == Call.client_id)
            .where(
                Call.batch_id.is_(None),
                Call.voice_call_id.isnot(None),
                Call.status.notin_(TERMINAL_STATUSES),
            )
            .order_by(Call.created_at)
            .limit(settings.open_calls_per_pass)
        )
    ).all()

    # Release the connection while the voice engine answers.
    await session.commit()
    executions: dict[uuid.UUID, dict[str, Any]] = {}
    for open_call, hours in open_calls:
        error: Exception | None = None
        execution = None
        try:
            voice_engine = await voice_engines.for_client(open_call.client_id)
            execution = await voice_engine.get_execution(str(open_call.voice_call_id))
        except (VoiceEngineError, SettingMissingError) as exc:
            logger.warning(
                "could not fetch execution %s: %s", open_call.voice_call_id, exc
            )
            error = exc
        if isinstance(execution, dict):
            executions[open_call.id] = execution
            if execution.get("status") in TERMINAL_STATUSES:
                continue
        silent_for = datetime.now(timezone.utc) - open_call.created_at
        if gives_up(silent_for, timedelta(hours=hours), error):
            executions[open_call.id] = {
                "id": open_call.voice_call_id,
                "status": "failed",
                "telephony_data": {"hangup_reason": NO_RESULT_REASON},
            }

    # A webhook can have changed them in the meantime.
    calls = await session.scalars(
        select(Call)
        .where(Call.id.in_(executions))
        .execution_options(populate_existing=True)
    )
    finished_call_ids: list[uuid.UUID] = []
    for saved_call in calls.all():
        execution = executions[saved_call.id]
        # Per-item isolation: a malformed execution must roll back only its own
        # savepoint, not discard every other call's update in this pass.
        try:
            async with session.begin_nested():
                call, just_finished = await sync_execution(
                    session, execution, existing=saved_call
                )
        except Exception:
            logger.exception(
                "skipping execution %s while syncing open calls", execution.get("id")
            )
            continue
        if call is not None and just_finished:
            finished_call_ids.append(call.id)
    await session.commit()

    for finished_call_id in finished_call_ids:
        await complete_call(finished_call_id, settings)
    return len(finished_call_ids)


async def recover_unnotified_calls(session: AsyncSession, settings: Settings) -> int:
    """Re-drive completion for finished calls that never notified the client.

    The durable backstop for both single and batch calls: a restart, a failed
    delivery or an AI outage leaves ``notified_at`` NULL on a finished call.
    """
    owed = await _owed_per_client(
        session,
        (Call.client_id, Call.id, Call.updated_at),
        Call.status.in_(TERMINAL_STATUSES),
        Call.notified_at.is_(None),
        # One never started is reported with its campaign's status.
        Call.voice_call_id.isnot(None),
    )
    return await _send_owed(
        owed,
        lambda call_id: complete_call(call_id, settings),
        settings.client_concurrency,
    )
