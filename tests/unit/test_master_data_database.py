"""Master data saved through its endpoints and read from memory, against a real Postgres.
Skipped unless TURING_TEST_DATABASE_URL points at a database whose name ends in ``_test``.
"""

from __future__ import annotations

import types
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.models import Base, Client, ClientConfig
from app.db.session import get_session
from app.dependencies import get_center_id, get_current_tenant
from app.routers import master_data
from app.services import client_settings
from tests.unit.test_refined_transcript_database import DATABASE_URL, pytestmark

__all__ = ["pytestmark"]

CLIENT, CENTER, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
_ITEM = {"code": "opd", "name": "OPD"}
_GROUP = {"code": "g", "name": "G", "outcomes": [{**_ITEM, "reasons": [_ITEM]}]}
_TYPE = {**_ITEM, "description": ""}


@pytest_asyncio.fixture
async def api(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    """The endpoints for one client; the centre is the one in X-Center-Id."""
    assert DATABASE_URL is not None
    engine = create_async_engine(DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(client_settings, "get_session_factory", lambda: sessions)
    monkeypatch.setattr(client_settings, "_clients", {})
    monkeypatch.setattr(client_settings, "_version", None)
    monkeypatch.setattr(client_settings, "_checked_at", float("-inf"))
    async with sessions() as session:
        session.add(Client(id=CLIENT, name="c", slug="c", status="active"))
        await session.flush()
        session.add(
            ClientConfig(
                client_id=CLIENT, analysis_llm_provider="openai", analysis_llm_model="m"
            )
        )
        await session.commit()

    async def session_for() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(master_data.router, prefix="/v1")
    app.dependency_overrides[get_session] = session_for
    app.dependency_overrides[get_current_tenant] = lambda: types.SimpleNamespace(
        client_id=CLIENT
    )

    def center(request: Request) -> uuid.UUID:
        return uuid.UUID(request.headers["X-Center-Id"])

    app.dependency_overrides[get_center_id] = center
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield client
    async with sessions() as session:
        await session.execute(delete(ClientConfig))
        await session.execute(delete(Client).where(Client.id == CLIENT))
        await session.commit()
    await engine.dispose()


async def _put(
    api: httpx.AsyncClient,
    kind: str,
    hour: int,
    center_id: uuid.UUID = CENTER,
    **body: Any,
) -> httpx.Response:
    return await api.put(
        f"/v1/master-data/{kind}",
        json={"read_at": f"2026-12-30T{hour}:00:00+00:00", **body},
        headers={"X-Center-Id": str(center_id)},
    )


@pytest.mark.asyncio
async def test_each_kind_is_saved_and_read_on_its_own(api: httpx.AsyncClient) -> None:
    details = {"hospital": {"name": "H"}, "center": {"name": "M"}}
    sent: list[tuple[str, dict[str, Any]]] = [
        ("center-details", details),
        ("pathways", {"items": [_ITEM]}),
        ("task-types", {"items": [_TYPE]}),
        ("outcomes", {"items": [_GROUP]}),
        ("escalation-types", {"items": [_TYPE]}),
    ]
    for kind, body in sent:
        assert (await _put(api, kind, 10, **body)).json() == {"saved": True}

    read = client_settings.master_data
    found = await read(CLIENT, CENTER, "center_details")
    assert found is not None and found["center"]["name"] == "M"
    assert await read(CLIENT, CENTER, "pathways") == [_ITEM]
    assert await read(CLIENT, CENTER, "task_types") == [_TYPE]
    assert await read(CLIENT, CENTER, "outcomes") == [_GROUP]
    assert await read(CLIENT, CENTER, "escalation_types") == [_TYPE]
    assert await read(CLIENT, OTHER, "pathways") is None


@pytest.mark.asyncio
async def test_an_older_reading_or_a_refused_list_changes_nothing(
    api: httpx.AsyncClient,
) -> None:
    newer = {"code": "ipd", "name": "IPD"}
    await _put(api, "pathways", 11, items=[newer])
    assert (await _put(api, "pathways", 10, items=[_ITEM])).json() == {"saved": False}
    assert (await _put(api, "pathways", 12, items=[])).status_code == 422
    # Another kind, or another centre, read earlier is its own.
    assert (await _put(api, "task-types", 10, items=[_TYPE])).json()["saved"]
    assert (await _put(api, "pathways", 10, OTHER, items=[_ITEM])).json()["saved"]
    read = client_settings.master_data
    assert await read(CLIENT, CENTER, "pathways") == [newer]
    assert await read(CLIENT, OTHER, "pathways") == [_ITEM]
