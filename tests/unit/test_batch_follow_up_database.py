"""Every call of a campaign gets a final status, against a real Postgres. Skipped unless
TURING_TEST_DATABASE_URL points at a database whose name ends in ``_test``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select

from app.config import get_settings
from app.core.call_status import NO_RESULT_REASON
from app.core.voice_engine import VoiceEngineError
from app.db.models import Batch, Call
from app.routers import batches
from app.schemas.batches import CreateBatchRequest, ScheduleBatchRequest
from app.services import (
    agent_sync,
    batch_follow_up,
    call_sync,
    outcome_notifier,
    store,
    tenants,
)
from app.services.batch_sync import sync_batch_executions
from tests.unit.test_refined_transcript_database import (  # noqa: F401
    _Tenant,
    pytestmark,
    tenant,
)

SETTINGS = get_settings()


def _ago(hours: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


class _Campaign:
    """One client's campaign and the voice engine it runs on."""

    def __init__(self, owner: _Tenant, monkeypatch: pytest.MonkeyPatch) -> None:
        self.owner = owner
        self.engine = AsyncMock()
        self.engine.get_batch.return_value = {"status": "running"}
        self.engine.get_batch_executions.return_value = []
        self.sent: list[dict[str, Any]] = []
        self.accepts = True

        async def forward(outcome: dict[str, Any], **_kwargs: Any) -> bool:
            self.sent.append(outcome)
            return self.accepts

        monkeypatch.setattr(outcome_notifier, "forward_outcome", forward)
        for module in (batch_follow_up, call_sync):
            monkeypatch.setattr(module, "get_session_factory", lambda: owner.sessions)
        monkeypatch.setattr(
            agent_sync, "variables_if_enabled", AsyncMock(return_value={})
        )

    async def create(self, *refs: str) -> str | None:
        body = CreateBatchRequest(
            agent_id="agent-1",
            recipients=[
                {"contact_number": "+910", "kalaam_patient_id": "", "client_ref": ref}
                for ref in refs
            ],
        )
        context: Any = SimpleNamespace(client_id=self.owner.client_id)
        async with self.owner.sessions() as session:
            answer = await batches.create_batch(
                body, False, context, uuid.uuid4(), self.engine, SETTINGS, session
            )
            await session.commit()
        return answer.batch_id

    async def change(self, **values: Any) -> None:
        async with self.owner.sessions() as session:
            batch = await session.scalar(self._batch())
            assert batch is not None
            for name, value in values.items():
                setattr(batch, name, value)
            await session.commit()

    def _batch(self) -> Any:
        return select(Batch).where(Batch.client_id == self.owner.client_id)

    async def batch(self) -> Batch:
        async with self.owner.sessions() as session:
            return (await session.execute(self._batch())).scalar_one()

    async def calls(self) -> dict[str | None, Call]:
        async with self.owner.sessions() as session:
            rows = await session.scalars(
                select(Call).where(Call.client_id == self.owner.client_id)
            )
            return {row.client_ref: row for row in rows}

    async def pull(self, *executions: dict[str, Any]) -> None:
        self.engine.get_batch_executions.return_value = list(executions)
        async with self.owner.sessions() as session:
            batch = (await session.execute(self._batch())).scalar_one()
            await sync_batch_executions(session, self.engine, batch, None, SETTINGS)

    async def follow_up(self) -> None:
        engines: Any = SimpleNamespace(for_client=AsyncMock(return_value=self.engine))
        await batch_follow_up.follow_up_open_batches(engines, SETTINGS)

    async def tell(self) -> dict[str, Any]:
        assert await call_sync._send_batch_status((await self.batch()).id)
        return self.sent[-1]


@pytest_asyncio.fixture
async def campaign(
    tenant: _Tenant,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> _Campaign:
    async with tenant.sessions() as session:
        config = await tenants.get_or_create_config(session, tenant.client_id)
        await tenants.update_config(session, config, webhook_url="http://k.invalid/x")
        await session.commit()
    found = _Campaign(tenant, monkeypatch)
    found.engine.create_batch.return_value = {
        "batch_id": f"b-{uuid.uuid4()}",
        "state": "created",
    }
    return found


def _execution(ref: str, status: str = "completed", **more: Any) -> dict[str, Any]:
    return {
        "id": f"exec-{uuid.uuid4()}",
        "status": status,
        "context_details": {"recipient_data": {"client_ref": ref}},
        **more,
    }


@pytest.mark.asyncio
async def test_everyone_is_saved_before_the_voice_engine_is_asked(
    campaign: _Campaign,
) -> None:
    seen: list[Any] = []

    async def refuse(**_kwargs: Any) -> None:
        seen.append((await campaign.batch()).status)
        seen.append(sorted(ref or "" for ref in await campaign.calls()))
        raise VoiceEngineError("down", status_code=503)

    campaign.engine.create_batch.side_effect = refuse
    with pytest.raises(VoiceEngineError):
        await campaign.create("a", "b")
    assert seen == ["submitting", ["a", "b"]]
    batch = await campaign.batch()
    assert batch.status == "failed" and batch.notified_at is not None
    assert {c.status for c in (await campaign.calls()).values()} == {"cancelled"}


@pytest.mark.parametrize("one_by_one", [False, True])
@pytest.mark.asyncio
async def test_a_result_fills_the_saved_call_and_a_retry_adds_one(
    campaign: _Campaign, one_by_one: bool
) -> None:
    await campaign.create("a", "b")
    saved = await campaign.calls()
    first, retry = _execution("a", "no-answer"), _execution("a")
    for execution in (first, retry):
        if one_by_one:
            batch = await campaign.batch()
            async with campaign.owner.sessions() as session:
                call, finished = await call_sync.sync_execution(
                    session, execution, batch=batch
                )
                assert call is not None and finished
                await session.commit()
        else:
            await campaign.pull(execution)
    async with campaign.owner.sessions() as session:
        rows = list(await session.scalars(select(Call).where(Call.client_ref == "a")))
        rows = [r for r in rows if r.client_id == campaign.owner.client_id]
    assert len(rows) == 2
    by_id = {row.voice_call_id: row for row in rows}
    assert by_id[first["id"]].id == saved["a"].id
    assert by_id[first["id"]].status == "no-answer"
    assert (await campaign.calls())["b"].voice_call_id is None


@pytest.mark.asyncio
async def test_a_running_or_future_campaign_is_never_cut_off(
    campaign: _Campaign,
) -> None:
    await campaign.create("a", "b")
    await campaign.change(status="scheduled", scheduled_at=_ago(-90).isoformat())
    await campaign.follow_up()
    campaign.engine.get_batch.assert_not_awaited()
    # It began long ago, but a call was made just now.
    await campaign.change(scheduled_at=_ago(100).isoformat())
    campaign.engine.get_batch_executions.return_value = [_execution("a", "in-progress")]
    await campaign.follow_up()
    calls = await campaign.calls()
    assert (calls["a"].status, calls["b"].status) == ("in-progress", "pending")
    assert (await campaign.batch()).status == "running"


@pytest.mark.asyncio
async def test_calls_without_a_result_end_as_failed_and_a_late_one_replaces_that(
    campaign: _Campaign,
) -> None:
    await campaign.create("a", "b")
    started = _execution("a", "in-progress")
    await campaign.pull(started)
    async with campaign.owner.sessions() as session:
        call = await session.scalar(
            select(Call).where(Call.voice_call_id == started["id"])
        )
        assert call is not None
        call.created_at = _ago(80)
        await session.commit()
    await campaign.change(status="scheduled", scheduled_at=_ago(81).isoformat())
    # Not asked because it is down: waits twice as long.
    campaign.engine.get_batch.side_effect = VoiceEngineError("down")
    await campaign.follow_up()
    assert {c.status for c in (await campaign.calls()).values()} == {
        "in-progress",
        "pending",
    }

    campaign.engine.get_batch.side_effect = None
    campaign.engine.get_batch.return_value = {"status": "running"}
    await campaign.follow_up()
    calls = await campaign.calls()
    assert {(c.status, c.hangup_reason) for c in calls.values()} == {
        ("failed", NO_RESULT_REASON)
    }
    told = await campaign.tell()
    assert (told["status"], told["calls_closed_as"]) == ("failed", "failed")
    assert (await campaign.calls())["b"].notified_at is not None
    assert (await campaign.batch()).notified_at is not None

    async with campaign.owner.sessions() as session:
        call = await session.get(Call, calls["a"].id)
        assert call is not None
        call.notified_at = _ago(0)
        await session.commit()
    # Late news that it is still going on changes nothing; its end does.
    await campaign.pull(started)
    assert (await campaign.calls())["a"].hangup_reason == NO_RESULT_REASON
    await campaign.pull({**started, "status": "completed", "transcript": "user: yes"})
    late = (await campaign.calls())["a"]
    assert (late.status, late.hangup_reason, late.notified_at) == (
        "completed",
        None,
        None,
    )


@pytest.mark.asyncio
async def test_a_stopped_campaigns_waiting_calls_are_cancelled(
    campaign: _Campaign,
) -> None:
    batch_id = await campaign.create("a", "b")
    assert batch_id
    await campaign.pull(_execution("a", "in-progress"))
    campaign.engine.stop_batch.return_value = {"state": "stopped"}
    context: Any = SimpleNamespace(client_id=campaign.owner.client_id)
    async with campaign.owner.sessions() as session:
        await batches.stop_batch(
            batch_id, BackgroundTasks(), context, campaign.engine, session
        )
    calls = await campaign.calls()
    assert (calls["a"].status, calls["b"].status) == ("in-progress", "cancelled")
    assert (await campaign.tell())["calls_closed_as"] == "cancelled"
    # The one being made then is still asked about.
    await campaign.change(updated_at=_ago(2))
    campaign.engine.get_batch_executions.return_value = [
        {"id": calls["a"].voice_call_id, "status": "completed"}
    ]
    await campaign.follow_up()
    assert (await campaign.calls())["a"].status == "completed"


@pytest.mark.asyncio
async def test_a_campaign_never_scheduled_is_cancelled_and_cannot_be_scheduled(
    campaign: _Campaign,
) -> None:
    batch_id = await campaign.create("a")
    assert batch_id
    campaign.engine.get_batch.return_value = {"status": "created"}
    await campaign.follow_up()
    assert (await campaign.batch()).status == "created"
    await campaign.change(created_at=_ago(73))
    await campaign.follow_up()
    assert (await campaign.batch()).status == "cancelled"
    assert (await campaign.tell())["calls_closed_as"] == "cancelled"
    context: Any = SimpleNamespace(client_id=campaign.owner.client_id)
    body = ScheduleBatchRequest(scheduled_at=_ago(-1).isoformat())
    async with campaign.owner.sessions() as session:
        with pytest.raises(HTTPException) as refused:
            await batches.schedule_batch(
                batch_id, body, context, campaign.engine, session
            )
    assert refused.value.status_code == 409
    campaign.engine.schedule_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_status_that_changes_while_it_is_sent_stays_owed(
    campaign: _Campaign, monkeypatch: pytest.MonkeyPatch
) -> None:
    await campaign.create("a")
    await campaign.change(status="stopped", notified_at=None)

    async def close_meanwhile(*_args: Any, **_kwargs: Any) -> bool:
        async with campaign.owner.sessions() as session:
            batch = await session.get(Batch, (await campaign.batch()).id)
            assert batch is not None
            await store.close_undialled_calls(session, batch, "cancelled")
            await session.commit()
        return True

    monkeypatch.setattr(outcome_notifier, "forward_outcome", close_meanwhile)
    batch = await campaign.batch()
    assert await call_sync._send_batch_status(batch.id)
    assert (await campaign.batch()).notified_at is None


@pytest.mark.parametrize(
    "silent,error,closed",
    [
        (71, None, False),
        (73, None, True),
        (73, VoiceEngineError("x", status_code=404), True),
        (73, VoiceEngineError("x", status_code=429), False),
        (73, VoiceEngineError("x"), False),
        (145, VoiceEngineError("x"), True),
    ],
)
def test_when_a_result_is_no_longer_awaited(
    silent: int, error: Exception | None, closed: bool
) -> None:
    limit = timedelta(hours=72)
    assert call_sync.gives_up(timedelta(hours=silent), limit, error) is closed


@pytest.mark.asyncio
async def test_a_single_call_without_a_result_is_closed(
    campaign: _Campaign, monkeypatch: pytest.MonkeyPatch
) -> None:
    call_id = await campaign.owner.add_call(
        status="ringing", transcript=None, voice_call_id=f"e-{uuid.uuid4()}"
    )
    async with campaign.owner.sessions() as session:
        call = await session.get(Call, call_id)
        assert call is not None
        call.created_at = _ago(80)
        await session.commit()
    campaign.engine.get_execution.return_value = {
        "id": call.voice_call_id,
        "status": "ringing",
    }
    completed: list[uuid.UUID] = []

    async def complete(done: uuid.UUID, _settings: Any) -> bool:
        completed.append(done)
        return await call_sync._analyse_and_send(done)

    monkeypatch.setattr(call_sync, "complete_call", complete)
    engines = cast(
        Any, SimpleNamespace(for_client=AsyncMock(return_value=campaign.engine))
    )
    async with campaign.owner.sessions() as session:
        await call_sync.sync_open_single_calls(session, engines, SETTINGS)
    assert completed == [call_id]
    assert campaign.sent[-1]["hangup_reason"] == NO_RESULT_REASON
    assert campaign.sent[-1]["analysis"] is None
