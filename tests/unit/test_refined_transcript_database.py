"""Claiming and recovery against a real Postgres. Skipped unless
TURING_TEST_DATABASE_URL points at a database whose name ends in ``_test``.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.models import Base, Batch, Call, Client, ClientConfig
from app.services import refined_transcript as service
from app.services import tenants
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
                for turn in json.loads(messages[1][1])
            ]
        )


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> _Model:
    fake = _Model()
    settings = TranscriptAgentSettings(
        google_api_key="test-key",
        transcript_agent_model="google_genai:test",
        transcript_agent_timeout_seconds=30,
    )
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
            await session.commit()

    async def stored(self, call_id: uuid.UUID) -> dict[str, Any] | None:
        async with self.sessions() as session:
            call = await session.get(Call, call_id)
            assert call is not None
            return call.refined_transcript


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
            ],
        )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(service, "get_session_factory", lambda: sessions)
    owner = _Tenant(sessions)
    name = f"refinement-test-{owner.client_id}"
    async with sessions() as session:
        session.add(Client(id=owner.client_id, name=name, slug=name, status="active"))
        await session.commit()

    yield owner

    async with sessions() as session:
        await session.execute(delete(Call).where(Call.client_id == owner.client_id))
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
    read_config = service.get_config

    async def read_together(*args: Any) -> ClientConfig | None:
        config = await read_config(*args)
        await asyncio.wait_for(both_have_read.wait(), timeout=10)
        return config

    monkeypatch.setattr(service, "get_config", read_together)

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

    for _ in range(5):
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


def _attempted(attempts: int, lines: list[Any] | None = None) -> dict[str, Any]:
    return {"attempts": attempts, "refined_at": None, "lines": lines}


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
    never_tried = await tenant.add_call()
    failed_twice = await tenant.add_call(refined_transcript=_attempted(2))
    skipped = [
        await tenant.add_call(refined_transcript=_attempted(3)),
        await tenant.add_call(refined_transcript=_attempted(1, lines=[{}])),
        await tenant.add_call(status="busy"),
        await tenant.add_call(transcript=None),
        await tenant.add_call(transcript=""),
        await tenant.add_call(created_at=now - timedelta(hours=25)),
    ]

    scheduled = await _scheduled(tenant, monkeypatch)

    assert {never_tried, failed_twice} <= set(scheduled)
    assert not set(skipped) & set(scheduled)


@pytest.mark.parametrize("language", [None, "fr"])
@pytest.mark.asyncio
async def test_recovery_skips_clients_without_a_language(
    tenant: _Tenant, monkeypatch: pytest.MonkeyPatch, language: str | None
) -> None:
    await tenant.set_language(language)
    call_id = await tenant.add_call()

    assert call_id not in await _scheduled(tenant, monkeypatch)
