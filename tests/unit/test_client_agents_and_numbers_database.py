"""A client's agents and phone numbers, on its own row; they need a real database."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.models import AgentCatalog, Base, Client, PhoneNumberCatalog
from app.services import agent_sync, phone_number_sync
from app.services.voice_engines import agent_clients
from tests.unit.test_refined_transcript_database import DATABASE_URL, pytestmark

__all__ = ["pytestmark"]

ONE, TWO = uuid.UUID(int=71), uuid.UUID(int=72)


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    assert DATABASE_URL is not None
    engine = create_async_engine(DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as opened:
        for client_id, slug in ((ONE, "one"), (TWO, "two")):
            opened.add(Client(id=client_id, name=slug, slug=slug))
        for agent_id, name in (("a", "Zed"), ("b", "Amy")):
            opened.add(
                AgentCatalog(voice_agent_id=agent_id, agent_name=name, is_present=True)
            )
        await opened.flush()
        yield opened
        await opened.rollback()
        for model in (Client, AgentCatalog, PhoneNumberCatalog):
            await opened.execute(delete(model))
        await opened.commit()
    await engine.dispose()


@pytest.mark.asyncio
async def test_an_agent_switched_off_keeps_its_name_and_variables(
    session: AsyncSession,
) -> None:
    await agent_sync.set_client_agents(session, ONE, ["a", "b"])
    await agent_sync.update_client_agent_config(
        session, ONE, "a", display_name="Asha", variable_overrides={"x": "1"}
    )
    # What is not given stays.
    await agent_sync.update_client_agent_config(session, ONE, "a", display_name="Usha")
    assert await agent_sync.variables_if_enabled(session, ONE, "a") == {"x": "1"}
    names = [c.agent_name for _, c in await agent_sync.list_client_agents(session, ONE)]
    assert names == ["Amy", "Zed"]

    await agent_sync.set_client_agents(session, ONE, ["b"])
    with pytest.raises(HTTPException) as refused:
        await agent_sync.variables_if_enabled(session, ONE, "a")
    assert refused.value.status_code == 403
    rows = {
        a.voice_agent_id: a
        for a, _ in await agent_sync.list_client_agent_config(session, ONE)
    }
    assert rows["a"] == agent_sync.ClientAgent("a", False, "Usha", {"x": "1"})
    assert await agent_sync.list_client_agents(session, TWO) == []


@pytest.mark.asyncio
async def test_an_agent_missing_from_the_catalog_is_listed_but_not_used(
    session: AsyncSession,
) -> None:
    await agent_sync.set_client_agents(session, ONE, ["a", "gone"])
    listed = await agent_sync.list_client_agent_config(session, ONE)
    assert [(a.voice_agent_id, c is None) for a, c in listed] == [
        ("a", False),
        ("gone", True),
    ]
    with pytest.raises(HTTPException):
        await agent_sync.variables_if_enabled(session, ONE, "gone")
    assert await agent_clients(session, ["a", "b"]) == {"a": ONE}


@pytest.mark.asyncio
async def test_a_client_has_only_the_numbers_given_to_it(session: AsyncSession) -> None:
    numbers = [
        PhoneNumberCatalog(phone_number=f"+91{n}", is_present=n != 3) for n in (2, 1, 3)
    ]
    session.add_all(numbers)
    await session.flush()
    await phone_number_sync.set_client_phone_numbers(
        session, ONE, [row.id for row in numbers]
    )
    assert await phone_number_sync.get_assigned_numbers(session, ONE) == [
        "+911",
        "+912",
    ]
    assert await phone_number_sync.get_assigned_numbers(session, TWO) == []
    await phone_number_sync.set_client_phone_numbers(session, ONE, [])
    assert await phone_number_sync.get_assigned_numbers(session, ONE) == []
