"""The transcript language endpoints and the call detail contract, with fake
sessions: no database, no network.
"""

from __future__ import annotations

import types
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient

from app.db.models import Call, ClientConfig
from app.db.session import get_session
from app.dependencies import get_current_tenant
from app.routers import admin as admin_router
from app.routers import calls as calls_router
from app.routers import me as me_router
from app.services import tenants

CODES = ["kn", "hi", "ta", "te", "ml", "mr", "bn", "gu", "pa", "or"]


class _Session:
    async def refresh(self, _row: Any, **_kwargs: Any) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def execute(self, _statement: Any) -> Any:
        return types.SimpleNamespace(scalar_one_or_none=lambda: None)


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> ClientConfig:
    stored = ClientConfig(settings={"voicemail": True, "nested": {"a": 1}})

    async def get_config(*_args: Any) -> ClientConfig:
        return stored

    monkeypatch.setattr(tenants, "get_config", get_config)
    monkeypatch.setattr(calls_router, "get_config", get_config)
    return stored


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(me_router.router)
    app.dependency_overrides[get_current_tenant] = lambda: types.SimpleNamespace(
        client_id=uuid.uuid4()
    )
    app.dependency_overrides[get_session] = _Session
    return TestClient(app)


@pytest.mark.usefixtures("config")
def test_get_returns_no_language_and_the_options(client: TestClient) -> None:
    body = client.get("/me/transcript-language").json()

    assert set(body) == {"language", "options"}
    assert body["language"] is None
    assert [option["code"] for option in body["options"]] == CODES
    assert body["options"][0] == {"code": "kn", "name": "Kannada"}


def test_saving_and_clearing_keeps_the_other_settings(
    client: TestClient, config: ClientConfig
) -> None:
    before = config.settings

    saved = client.put("/me/transcript-language", json={"language": "kn"})

    assert saved.status_code == 200
    assert saved.json()["language"] == "kn"
    assert config.settings == {
        "voicemail": True,
        "nested": {"a": 1},
        "transcript_language": "kn",
    }
    # A JSONB column only records a change when it is given a new dict.
    assert config.settings is not before
    assert client.get("/me/transcript-language").json() == saved.json()

    cleared = client.put("/me/transcript-language", json={"language": None})

    assert cleared.json()["language"] is None
    assert config.settings is not None
    assert config.settings["voicemail"] is True
    assert client.get("/me/transcript-language").json()["language"] is None


@pytest.mark.parametrize(
    "body", [{"language": "fr"}, {"language": "KN"}, {"language": ""}, {}]
)
def test_unknown_language_is_rejected_and_not_saved(
    client: TestClient, config: ClientConfig, body: dict[str, Any]
) -> None:
    response = client.put("/me/transcript-language", json=body)

    assert response.status_code == 422
    assert config.settings == {"voicemail": True, "nested": {"a": 1}}


LINE = {"speaker": "agent", "original": "नमस्ते", "regional": "ನಮಸ್ಕಾರ", "english": "Hi"}


def _call(refined: dict[str, Any] | None) -> Call:
    return Call(
        id=uuid.uuid4(),
        client_id=uuid.uuid4(),
        agent_id="agent-1",
        voice_call_id="exec-1",
        status="completed",
        transcript="assistant: नमस्ते",
        refined_transcript=refined,
        created_at=datetime.now(timezone.utc),
    )


async def _client_detail(call: Call, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def find(*_args: Any) -> Call:
        return call

    monkeypatch.setattr(calls_router, "get_call_by_voice_id", find)
    return await calls_router.get_call(
        "exec-1",
        BackgroundTasks(),
        tenant=types.SimpleNamespace(client_id=call.client_id, slug="c"),
        voice_engine=None,
        settings=None,
        session=_Session(),
    )


async def _admin_detail(call: Call, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def find(*_args: Any) -> Call:
        return call

    monkeypatch.setattr(admin_router, "get_call_by_voice_id", find)

    async def owner(*_args: Any) -> Any:
        return types.SimpleNamespace(slug="c")

    monkeypatch.setattr(admin_router.tenants, "get_client", owner)
    return await admin_router.admin_get_call(call.client_id, "exec-1", _Session())


@pytest.mark.parametrize("detail", [_client_detail, _admin_detail])
@pytest.mark.usefixtures("config")
@pytest.mark.asyncio
async def test_call_detail_carries_the_refined_transcript(
    monkeypatch: pytest.MonkeyPatch, detail: Any
) -> None:
    stored = {
        "language": "kn",
        "attempts": 1,
        "model": "m",
        "refined_at": datetime.now(timezone.utc).isoformat(),
        "lines": [LINE],
    }

    body = (await detail(_call(stored), monkeypatch)).model_dump(mode="json")

    assert body["refined_transcript_status"] == "ready"
    assert body["refined_transcript"] == {
        "language": "kn",
        "language_name": "Kannada",
        "lines": [LINE],
    }
    assert body["transcript"] == "assistant: नमस्ते"


@pytest.mark.parametrize("detail", [_client_detail, _admin_detail])
@pytest.mark.asyncio
async def test_call_detail_without_lines(
    config: ClientConfig, monkeypatch: pytest.MonkeyPatch, detail: Any
) -> None:
    off = await detail(_call(None), monkeypatch)
    config.settings = {"transcript_language": "kn"}
    pending = await detail(_call(None), monkeypatch)

    assert (off.refined_transcript, off.refined_transcript_status) == (None, "off")
    assert (pending.refined_transcript, pending.refined_transcript_status) == (
        None,
        "pending",
    )
