"""Gives every campaign call a final status, whether or not the voice engine ever reports one.

Webhooks normally bring the results. This pass asks for those of the campaigns still open, and
closes what stays without an answer for ``client_config.no_response_hours``. A result that comes
later still replaces that (app/services/store.py) and is sent.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.call_status import (
    BATCH_ENDED_EARLY_STATUSES,
    BATCH_ENDED_STATUSES,
    NO_RESULT_REASON,
    TERMINAL_STATUSES,
)
from app.core.voice_engine import VoiceEngineError
from app.db.models import Batch, Call, ClientConfig
from app.db.session import get_session_factory
from app.services.batch_sync import refresh_batch_status, sync_batch_executions
from app.services.call_sync import gives_up
from app.services.client_settings import SettingMissingError
from app.services.store import close_undialled_calls, coerce_timestamp
from app.services.voice_engines import VoiceEngines

logger = logging.getLogger("turing.batch_follow_up")

# An ended campaign with calls still open is asked about this often; also how long a
# campaign may take to be created on the voice engine.
_AN_HOUR = timedelta(hours=1)


async def follow_up_open_batches(
    voice_engines: VoiceEngines, settings: Settings
) -> int:
    """Refresh every open campaign; returns how many there were."""
    has_open_calls = exists().where(
        Call.batch_id == Batch.id, Call.status.notin_(TERMINAL_STATUSES)
    )
    async with get_session_factory()() as session:
        open_batches = (
            await session.execute(
                select(Batch.id, ClientConfig.no_response_hours)
                .join(ClientConfig, ClientConfig.client_id == Batch.client_id)
                .where(
                    or_(
                        Batch.status.notin_(BATCH_ENDED_STATUSES),
                        (Batch.updated_at < func.now() - _AN_HOUR) & has_open_calls,
                    )
                )
                .order_by(Batch.created_at)
            )
        ).all()
    for batch_id, hours in open_batches:
        try:
            async with get_session_factory()() as session:
                await _follow_up(
                    session, batch_id, timedelta(hours=hours), voice_engines, settings
                )
                await session.commit()
        except Exception:
            logger.exception("Follow-up failed for batch %s", batch_id)
    return len(open_batches)


async def _follow_up(
    session: AsyncSession,
    batch_id: uuid.UUID,
    limit: timedelta,
    voice_engines: VoiceEngines,
    settings: Settings,
) -> None:
    batch = await session.get(Batch, batch_id)
    if batch is None:
        return
    silent_for = datetime.now(timezone.utc) - await _last_heard_of(session, batch)
    if batch.voice_batch_id is None:
        # Never created on the voice engine, and its client was told so.
        if silent_for > _AN_HOUR:
            batch.status, batch.notified_at = "failed", datetime.now(timezone.utc)
            await close_undialled_calls(session, batch, "cancelled")
        return
    if silent_for < timedelta(0):
        return

    # Release the connection while the voice engine answers.
    await session.commit()
    overdue = silent_for > limit
    try:
        voice_engine = await voice_engines.for_client(batch.client_id)
        if batch.status not in BATCH_ENDED_STATUSES:
            await refresh_batch_status(voice_engine, batch)
        if overdue or batch.status in BATCH_ENDED_STATUSES:
            await sync_batch_executions(session, voice_engine, batch, None, settings)
    except (VoiceEngineError, SettingMissingError) as exc:
        logger.warning("could not refresh batch %s: %s", batch.voice_batch_id, exc)
        if not gives_up(silent_for, limit, exc):
            await _touch(session, batch)
            return

    if batch.status in BATCH_ENDED_EARLY_STATUSES:
        await close_undialled_calls(session, batch, "cancelled")
    elif overdue and batch.scheduled_at is None and batch.status == "created":
        batch.status = "cancelled"
        await close_undialled_calls(session, batch, "cancelled")
    if overdue:
        await _close_unanswered(session, batch, limit)
    await _touch(session, batch)


async def _last_heard_of(session: AsyncSession, batch: Batch) -> datetime:
    """When it was due to start, or its latest call started or ended."""
    latest = await session.scalar(
        select(func.max(func.greatest(Call.created_at, Call.ended_at))).where(
            Call.batch_id == batch.id, Call.voice_call_id.isnot(None)
        )
    )
    due = coerce_timestamp(batch.scheduled_at) or batch.created_at
    return max(due, latest) if latest else due


async def _close_unanswered(
    session: AsyncSession, batch: Batch, limit: timedelta
) -> None:
    # What was just read can include a call that has only now started.
    if datetime.now(timezone.utc) - await _last_heard_of(session, batch) <= limit:
        return
    await close_undialled_calls(session, batch, "failed")
    await session.execute(
        update(Call)
        .where(Call.batch_id == batch.id, Call.status.notin_(TERMINAL_STATUSES))
        .values(status="failed", hangup_reason=NO_RESULT_REASON, notified_at=None)
        .execution_options(synchronize_session=False)
    )
    if batch.status not in BATCH_ENDED_STATUSES:
        batch.status, batch.notified_at = "failed", None
    logger.warning("Batch %s closed without all its results", batch.voice_batch_id)


async def _touch(session: AsyncSession, batch: Batch) -> None:
    await session.flush()
    await session.execute(
        update(Batch)
        .where(Batch.id == batch.id)
        .values(updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
