"""Calling hours against a real Postgres. Skipped unless TURING_TEST_DATABASE_URL
points at a database whose name ends in ``_test``.
"""

from __future__ import annotations

import types
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.voice_engine import VoiceEngineError
from app.db.models import AgentCatalog, Base, Client, ClientAgentConfig, ClientConfig
from app.schemas.calls import MakeCallRequest
from app.services import call_placement, calling_hours
from tests.unit.test_refined_transcript_database import DATABASE_URL, pytestmark

__all__ = ["pytestmark"]


class _Engine:
    def __init__(self, *, refuses: bool = False) -> None:
        self.refuses = refuses
        self.done: list[Any] = []

    async def set_calling_hours(self, agent_id: str, start: int, end: int) -> None:
        if self.refuses:
            raise VoiceEngineError("no")
        self.done.append((agent_id, start, end))

    async def make_call(self, _payload: dict[str, Any]) -> dict[str, Any]:
        self.done.append("call")
        return {"message": "done", "status": "queued"}


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    assert DATABASE_URL is not None
    engine = create_async_engine(DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as opened:
        yield opened
        await opened.rollback()
        for model in (ClientAgentConfig, ClientConfig, AgentCatalog, Client):
            await opened.execute(delete(model))
        await opened.commit()
    await engine.dispose()


async def _client(session: AsyncSession, agent_id: str, **hours: int) -> uuid.UUID:
    client_id = uuid.uuid4()
    session.add(Client(id=client_id, name=str(client_id), slug=str(client_id)[:30]))
    await session.flush()
    session.add(ClientConfig(client_id=client_id, **hours))
    session.add(
        ClientAgentConfig(client_id=client_id, voice_agent_id=agent_id, enabled=True)
    )
    await session.flush()
    return client_id


async def _agent(session: AsyncSession) -> str:
    agent_id = str(uuid.uuid4())
    session.add(AgentCatalog(voice_agent_id=agent_id, is_present=True))
    await session.flush()
    return agent_id


@pytest.mark.asyncio
async def test_an_agent_gets_the_default_hours_once(session: AsyncSession) -> None:
    agent_id, engine = await _agent(session), _Engine()
    await _client(session, agent_id)
    await calling_hours.ensure(session, engine, agent_id)
    await calling_hours.ensure(session, engine, agent_id)
    assert engine.done == [(agent_id, 9, 20)]


@pytest.mark.asyncio
async def test_a_shared_agent_gets_the_common_hours(session: AsyncSession) -> None:
    agent_id, engine = await _agent(session), _Engine()
    await _client(session, agent_id, call_start_hour=8, call_end_hour=19)
    await _client(session, agent_id, call_start_hour=10, call_end_hour=21)
    await calling_hours.ensure(session, engine, agent_id)
    assert engine.done == [(agent_id, 10, 19)]

    await _client(session, agent_id, call_start_hour=20, call_end_hour=21)
    with pytest.raises(HTTPException) as refused:
        await calling_hours.ensure(session, engine, agent_id)
    assert refused.value.status_code == 409


@pytest.mark.parametrize("refuses", [False, True])
@pytest.mark.asyncio
async def test_no_call_before_its_agent_has_the_hours(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, refuses: bool
) -> None:
    agent_id, engine = await _agent(session), _Engine(refuses=refuses)
    client_id = await _client(session, agent_id)

    async def settings(_client_id: uuid.UUID) -> ClientConfig:
        return ClientConfig(validate_agent_variables=False)

    monkeypatch.setattr(call_placement.client_settings, "get", settings)
    place = call_placement.place_call(
        session,
        client_id=client_id,
        body=MakeCallRequest(agent_id=agent_id, recipient_phone_number="+910000000000"),
        voice_engine=engine,  # type: ignore[arg-type]
    )
    if refuses:
        with pytest.raises(VoiceEngineError):
            await place
        assert engine.done == []
    else:
        await place
        assert engine.done == [(agent_id, 9, 20), "call"]


@pytest.mark.asyncio
async def test_the_sync_sets_the_others_when_one_agent_fails(
    session: AsyncSession,
) -> None:
    bad, good = await _agent(session), await _agent(session)
    for agent_id in (bad, good):
        await _client(session, agent_id)
    engines = {bad: _Engine(refuses=True), good: _Engine()}

    async def for_agent(_session: AsyncSession, agent_id: str) -> _Engine:
        return engines[agent_id]

    voice_engines: Any = types.SimpleNamespace(for_agent=for_agent)
    await calling_hours.ensure_all(session, voice_engines)
    assert engines[good].done == [(good, 9, 20)]
    rows = {a.voice_agent_id: a for a in await session.scalars(select(AgentCatalog))}
    assert rows[bad].call_start_hour is None and rows[good].call_end_hour == 20


@pytest.mark.parametrize(
    ("snapshot", "expected"),
    [
        ({"calling_guardrails": {"call_start_hour": 7, "call_end_hour": 22}}, (7, 22)),
        ({"agent_config": {"calling_guardrails": None}}, (None, None)),
        ({"agent_name": "x"}, (9, 20)),
    ],
)
def test_hours_changed_on_the_engine_are_noticed(
    snapshot: dict[str, Any], expected: tuple[int | None, int | None]
) -> None:
    agent = AgentCatalog(call_start_hour=9, call_end_hour=20)
    calling_hours.note_engine_hours(agent, snapshot)
    assert (agent.call_start_hour, agent.call_end_hour) == expected
