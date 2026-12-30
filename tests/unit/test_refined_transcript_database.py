"""Claiming and recovery against a real Postgres. Skipped unless
TURING_TEST_DATABASE_URL points at a database whose name ends in ``_test``.
"""

from __future__ import annotations

import asyncio
import json
import os
import types
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.models import (
    Base,
    Batch,
    Call,
    CallAnalysis,
    Client,
    ClientConfig,
    ClientMasterData,
)
from app.db.session import get_session
from app.dependencies import get_current_tenant
from app.routers import calls as calls_router
from app.services import refined_transcript as service
from app.services import client_settings, tenants
from app.transcript_agent import agent
from app.transcript_agent.config import TranscriptAgentSettings
from app.transcript_agent.schemas import RefinedTurn, RefinedTurns

DATABASE_URL = os.environ.get("TURING_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="TURING_TEST_DATABASE_URL is not set"
)


class _Model:
    def __init__(self) -> None:
        self.requests = 0
        self.error: Exception | None = None

    def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _Model:
        return self

    async def ainvoke(self, messages: list[tuple[str, str]]) -> RefinedTurns:
        self.requests += 1
        if self.error:
            raise self.error
        return RefinedTurns(
            turns=[
                RefinedTurn(number=turn["number"], regional="ಸರಿ", english="Okay")
                for turn in json.loads(messages[1][1].splitlines()[-1])
            ]
        )


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> _Model:
    fake = _Model()
    settings = TranscriptAgentSettings(
        transcript_agent_model="google_genai:test",
        transcript_agent_timeout_seconds=30,
    )
    monkeypatch.setattr(service.client_settings, "decrypt", lambda stored, _key: stored)
    monkeypatch.setattr(agent, "_chat_model", lambda *_args, **_kwargs: fake)
    monkeypatch.setattr(service, "get_transcript_agent_settings", lambda: settings)
    return fake


class _Tenant:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions
        self.client_id = uuid.uuid4()

    async def add_call(self, **overrides: Any) -> uuid.UUID:
        values: dict[str, Any] = {
            "status": "completed",
            "transcript": "assistant: नमस्ते\nuser: हाँ",
        }
        values.update(overrides)
        call = Call(
            id=uuid.uuid4(), client_id=self.client_id, agent_id="agent-1", **values
        )
        async with self.sessions() as session:
            session.add(call)
            await session.commit()
        return call.id

    async def set_language(self, language: str | None) -> None:
        async with self.sessions() as session:
            await tenants.set_transcript_language(session, self.client_id, language)
            config = await tenants.get_or_create_config(session, self.client_id)
            await tenants.update_config(session, config, google_api_key_enc="k")
            await session.commit()
        await client_settings.refresh()

    async def call(self, call_id: uuid.UUID) -> Call:
        async with self.sessions() as session:
            call = await session.get(Call, call_id)
        assert call is not None
        return call

    async def stored(self, call_id: uuid.UUID) -> dict[str, Any] | None:
        return (await self.call(call_id)).refined_transcript

    async def end_cooldown(self, call_id: uuid.UUID) -> None:
        stored = await self.stored(call_id)
        assert stored is not None
        failed_at = datetime.now(timezone.utc) - timedelta(minutes=6)
        async with self.sessions() as session:
            await session.execute(
                update(Call)
                .where(Call.id == call_id)
                .values(
                    refined_transcript={**stored, "failed_at": failed_at.isoformat()}
                )
            )
            await session.commit()


@pytest_asyncio.fixture
async def tenant(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Tenant]:
    assert DATABASE_URL is not None
    if not (make_url(DATABASE_URL).database or "").endswith("_test"):
        pytest.fail("TURING_TEST_DATABASE_URL must name a database ending in _test")

    engine = create_async_engine(DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[
                Client.__table__,
                ClientConfig.__table__,
                Batch.__table__,
                Call.__table__,
                CallAnalysis.__table__,
                ClientMasterData.__table__,
            ],
        )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(service, "get_session_factory", lambda: sessions)
    monkeypatch.setattr(client_settings, "get_session_factory", lambda: sessions)
    owner = _Tenant(sessions)
    name = f"refinement-test-{owner.client_id}"
    async with sessions() as session:
        session.add(Client(id=owner.client_id, name=name, slug=name, status="active"))
        await session.commit()

    yield owner

    async with sessions() as session:
        await session.execute(delete(Call).where(Call.client_id == owner.client_id))
        await session.execute(delete(Batch).where(Batch.client_id == owner.client_id))
        await session.execute(
            delete(ClientConfig).where(ClientConfig.client_id == owner.client_id)
        )
        await session.execute(delete(Client).where(Client.id == owner.client_id))
        await session.commit()
    await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_runs_pay_once(
    tenant: _Tenant, model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    await tenant.set_language("kn")
    call_id = await tenant.add_call()
    both_have_read = asyncio.Barrier(2)
    read_config = client_settings.get

    async def read_together(client_id: uuid.UUID) -> ClientConfig:
        config = await read_config(client_id)
        await asyncio.wait_for(both_have_read.wait(), timeout=10)
        return config

    monkeypatch.setattr(client_settings, "get", read_together)

    await asyncio.gather(service.refine_call(call_id), service.refine_call(call_id))

    assert model.requests == 1
    stored = await tenant.stored(call_id)
    assert stored is not None
    assert stored["attempts"] == 1
    assert len(stored["lines"]) == 2


@pytest.mark.asyncio
async def test_failed_attempts_are_counted_in_the_database(
    tenant: _Tenant, model: _Model
) -> None:
    await tenant.set_language("kn")
    call_id = await tenant.add_call()
    model.error = RuntimeError("model down")

    await service.refine_call(call_id)
    await service.refine_call(call_id)
    assert model.requests == 1

    for _ in range(4):
        await tenant.end_cooldown(call_id)
        await service.refine_call(call_id)

    assert model.requests == 3
    stored = await tenant.stored(call_id)
    assert stored is not None
    assert (stored["attempts"], stored["lines"]) == (3, None)


@pytest.mark.asyncio
async def test_language_is_saved_beside_the_other_settings(tenant: _Tenant) -> None:
    async with tenant.sessions() as session:
        session.add(ClientConfig(client_id=tenant.client_id, settings={"keep": 1}))
        await session.commit()

    for language in ("kn", None):
        await tenant.set_language(language)
        async with tenant.sessions() as session:
            config = await tenants.get_config(session, tenant.client_id)
        assert config is not None
        assert config.settings == {"keep": 1, "transcript_language": language}


def _attempted(
    attempts: int,
    lines: list[Any] | None = None,
    failed_ago: timedelta | None = None,
) -> dict[str, Any]:
    failed_at = datetime.now(timezone.utc) - failed_ago if failed_ago else None
    return {
        "attempts": attempts,
        "refined_at": None,
        "failed_at": failed_at.isoformat() if failed_at else None,
        "lines": lines,
    }


async def _scheduled(
    tenant: _Tenant, monkeypatch: pytest.MonkeyPatch
) -> list[uuid.UUID]:
    scheduled: list[uuid.UUID] = []
    monkeypatch.setattr(service, "schedule_refinement", scheduled.append)
    async with tenant.sessions() as session:
        await service.recover_refined_transcripts(session)
    return scheduled


@pytest.mark.asyncio
async def test_recovery_picks_only_recent_unfinished_connected_calls(
    tenant: _Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    await tenant.set_language("kn")
    now = datetime.now(timezone.utc)
    day_old = now - timedelta(hours=25)
    picked = [
        await tenant.add_call(),
        await tenant.add_call(
            refined_transcript=_attempted(2, failed_ago=timedelta(minutes=6))
        ),
        await tenant.add_call(created_at=now - timedelta(days=3)),
    ]
    skipped = [
        await tenant.add_call(refined_transcript=_attempted(3)),
        await tenant.add_call(refined_transcript=_attempted(1, lines=[{}])),
        await tenant.add_call(
            refined_transcript=_attempted(1, failed_ago=timedelta(minutes=1))
        ),
        await tenant.add_call(status="busy"),
        await tenant.add_call(transcript=None),
        await tenant.add_call(transcript=""),
        await tenant.add_call(created_at=day_old, updated_at=day_old),
        await tenant.add_call(created_at=now - timedelta(days=8)),
    ]

    scheduled = await _scheduled(tenant, monkeypatch)

    assert set(picked) <= set(scheduled)
    assert not set(skipped) & set(scheduled)


@pytest.mark.asyncio
async def test_recovery_takes_fewest_attempts_first_then_newest(
    tenant: _Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    await tenant.set_language("kn")
    now = datetime.now(timezone.utc)
    retried = await tenant.add_call(refined_transcript=_attempted(1))
    older = await tenant.add_call(created_at=now - timedelta(hours=2))
    newer = await tenant.add_call(created_at=now - timedelta(hours=1))

    scheduled = await _scheduled(tenant, monkeypatch)

    ours = {retried, older, newer}
    assert [call_id for call_id in scheduled if call_id in ours] == [
        newer,
        older,
        retried,
    ]


@pytest.mark.asyncio
async def test_transcript_without_spoken_turns_leaves_recovery(
    tenant: _Tenant, model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    await tenant.set_language("kn")
    call_id = await tenant.add_call(transcript="no speaker here")

    await service.refine_call(call_id)

    assert model.requests == 0
    assert call_id not in await _scheduled(tenant, monkeypatch)


@pytest.mark.parametrize("error", [None, RuntimeError("model down")])
@pytest.mark.asyncio
async def test_refinement_does_not_change_updated_at(
    tenant: _Tenant, model: _Model, error: Exception | None
) -> None:
    await tenant.set_language("kn")
    ended_at = datetime.now(timezone.utc) - timedelta(hours=1)
    call_id = await tenant.add_call(updated_at=ended_at)
    model.error = error

    await service.refine_call(call_id)

    call = await tenant.call(call_id)
    assert model.requests == 1
    assert call.refined_transcript is not None
    assert call.updated_at == ended_at


class _VoiceEngine:
    async def get_execution(self, execution_id: str) -> dict[str, Any]:
        return {
            "id": execution_id,
            "status": "completed",
            "transcript": "assistant: नमस्ते\nuser: हाँ",
        }


@pytest.mark.asyncio
async def test_detail_of_a_call_completed_by_the_same_request(
    tenant: _Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    await tenant.set_language("kn")
    execution_id = f"exec-{uuid.uuid4()}"
    await tenant.add_call(
        status="in-progress", transcript=None, voice_call_id=execution_id
    )

    async def complete_call(*_args: Any) -> None:
        return None

    async def session_dependency() -> AsyncIterator[AsyncSession]:
        async with tenant.sessions() as session:
            yield session
            await session.commit()

    monkeypatch.setattr(calls_router, "complete_call", complete_call)
    app = FastAPI()
    app.include_router(calls_router.router)
    app.dependency_overrides[get_session] = session_dependency
    app.dependency_overrides[get_current_tenant] = lambda: types.SimpleNamespace(
        client_id=tenant.client_id, slug="c"
    )
    app.dependency_overrides[calls_router.get_voice_engine] = _VoiceEngine
    app.dependency_overrides[calls_router.get_settings] = lambda: None

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            f"/calls/{execution_id}", headers={"X-Patient-Id": "none"}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["refined_transcript_status"] == "pending"


@pytest.mark.parametrize("language", [None, "fr"])
@pytest.mark.asyncio
async def test_recovery_skips_clients_without_a_language(
    tenant: _Tenant, monkeypatch: pytest.MonkeyPatch, language: str | None
) -> None:
    await tenant.set_language(language)
    call_id = await tenant.add_call()

    assert call_id not in await _scheduled(tenant, monkeypatch)
