"""When a call ended, against a real Postgres. Skipped unless
TURING_TEST_DATABASE_URL points at a database whose name ends in ``_test``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import pytest

from app.db.models import Batch
from app.services import call_sync, store
from tests.unit.test_refined_transcript_database import (  # noqa: F401
    _Tenant,
    model,
    pytestmark,
    tenant,
)


@pytest.mark.parametrize("in_batch", [True, False])
@pytest.mark.asyncio
async def test_a_finished_call_keeps_its_end_until_its_status_changes(
    tenant: _Tenant,  # noqa: F811
    in_batch: bool,
) -> None:
    execution_id = f"exec-{uuid.uuid4()}"
    call_id = await tenant.add_call(
        status="queued", transcript=None, voice_call_id=execution_id
    )

    async def ended_after(status: str, touched_at: str) -> datetime | None:
        payload: dict[str, Any] = {
            "id": execution_id,
            "status": status,
            "updated_at": touched_at,
        }
        async with tenant.sessions() as session:
            if in_batch:
                batch = Batch(
                    id=uuid.uuid4(), client_id=tenant.client_id, agent_id="agent-1"
                )
                await store.upsert_batch_calls(session, batch, [payload])
            else:
                await store.upsert_call_from_execution(session, payload)
            await session.commit()
        return (await tenant.call(call_id)).ended_at

    first, second = "2026-12-05T17:30:00+00:00", "2026-12-06T09:00:00+00:00"
    assert await ended_after("ringing", first) is None
    assert await ended_after("no-answer", first) == datetime.fromisoformat(first)
    assert await ended_after("no-answer", second) == datetime.fromisoformat(first)
    # Dialled again under the same execution: a new end.
    assert await ended_after("completed", second) == datetime.fromisoformat(second)


@pytest.mark.asyncio
async def test_a_batch_call_is_saved_whole_and_finishes_once(
    tenant: _Tenant,  # noqa: F811
) -> None:
    batch = Batch(
        client_id=tenant.client_id, agent_id="agent-1", voice_batch_id=f"{uuid.uuid4()}"
    )
    payload = {
        "id": f"exec-{uuid.uuid4()}",
        "batch_id": batch.voice_batch_id,
        "status": "completed",
        "transcript": "user: yes",
    }
    async with tenant.sessions() as session:
        session.add(batch)
        await session.flush()
        call, finished = await call_sync.sync_execution(session, payload)
        assert call is not None and finished
        assert (call.batch_id, call.agent_id) == (batch.id, "agent-1")
        assert (call.status, call.transcript) == ("completed", "user: yes")
        same, finished_again = await call_sync.sync_execution(session, payload)
        assert same is call and not finished_again
        await session.rollback()
