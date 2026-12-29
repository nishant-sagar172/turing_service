"""Pulls a batch's executions from the voice engine and syncs them into
``calls``. Shared by the manual reconcile GET (app/routers/batches.py) and
the automatic sync triggered by Bolna's batch-completion webhook
(app/routers/webhooks.py) — both need the exact same upsert + completion
behavior, just from different entry points.
"""

from __future__ import annotations

import logging
from typing import Any, cast

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.call_status import normalize_batch_status
from app.core.voice_engine import VoiceEngineClient
from app.db.models import Batch
from app.services.call_sync import (
    calls_owing_completion,
    complete_call,
    sync_execution,
)
from app.services.store import upsert_batch_calls

logger = logging.getLogger("turing.batch_sync")


async def refresh_batch_status(voice_engine: VoiceEngineClient, batch: Batch) -> None:
    """Read a campaign's status from the voice engine; a new one is owed to the client."""
    live = await voice_engine.get_batch(str(batch.voice_batch_id))
    if not isinstance(live, dict):
        return
    status = normalize_batch_status(live.get("status"))
    if status and status != batch.status:
        batch.status, batch.notified_at = status, None
    if live.get("valid_contacts") is not None:
        batch.valid_count = live["valid_contacts"]
    if live.get("scheduled_at"):
        batch.scheduled_at = str(live["scheduled_at"])


async def sync_batch_executions(
    session: AsyncSession,
    voice_engine: VoiceEngineClient,
    batch: Batch,
    background_tasks: BackgroundTasks | None,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Fetch every execution for ``batch`` from the voice engine, save them
    into ``calls``, and complete the finished ones that still owe an outcome
    (without ``background_tasks``, the recovery pass does)."""
    if batch.voice_batch_id is None:
        return []
    result = await voice_engine.get_batch_executions(batch.voice_batch_id)
    items: list[dict[str, Any]] = cast(
        list[dict[str, Any]],
        [item for item in result if isinstance(item, dict)]
        if isinstance(result, list)
        else [],
    )

    client_id = batch.client_id
    size = settings.calls_per_statement
    for start in range(0, len(items), size):
        chunk = [
            item
            for item in items[start : start + size]
            if item.get("id") or item.get("execution_id")
        ]
        for item in chunk:
            item.setdefault("batch_id", batch.voice_batch_id)
        try:
            async with session.begin_nested():
                await upsert_batch_calls(session, batch, chunk)
        except Exception:
            logger.warning(
                "saving batch %s one call at a time",
                batch.voice_batch_id,
                exc_info=True,
            )
            await _save_one_by_one(session, batch, chunk)
        if background_tasks is None:
            continue
        owing = await calls_owing_completion(
            session,
            client_id,
            [str(item.get("id") or item.get("execution_id")) for item in chunk],
        )
        for call_id in owing:
            background_tasks.add_task(complete_call, call_id, settings)

    # Background completion reads these rows from its own session.
    await session.commit()
    return items


async def _save_one_by_one(
    session: AsyncSession, batch: Batch, items: list[dict[str, Any]]
) -> None:
    """Fallback that skips only the malformed execution, not its whole group."""
    voice_batch_id = batch.voice_batch_id
    for item in items:
        try:
            async with session.begin_nested():
                await sync_execution(session, item, batch=batch)
        except Exception:
            logger.exception(
                "skipping execution %s while syncing batch %s",
                item.get("id"),
                voice_batch_id,
            )
