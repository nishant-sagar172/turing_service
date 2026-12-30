"""Recording links: tenant scoping and never leaking the engine key."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app.core.voice_engine import VoiceEngineClient, VoiceEngineError
from app.routers import calls

ENGINE = "https://engine.test"
SIGNED = "https://audio.test/a.mp3?signature=x"


def _client(handler: Any) -> VoiceEngineClient:
    client = VoiceEngineClient("secret", ENGINE)
    client._client = httpx.AsyncClient(
        base_url=ENGINE, transport=httpx.MockTransport(handler)
    )
    return client


def test_returns_the_redirect_target_without_following_it() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(307, headers={"location": SIGNED})

    link = asyncio.run(
        _client(handler).get_recording_link(f"{ENGINE}/recordings/call/1")
    )
    assert link == SIGNED
    assert seen == ["engine.test"]


@pytest.mark.parametrize("url", ["https://evil.test/a", "http://engine.test/a"])
def test_key_is_never_sent_to_another_host(url: str) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise AssertionError("must not be requested")

    with pytest.raises(VoiceEngineError):
        asyncio.run(_client(handler).get_recording_link(url))


def test_engine_refusal_keeps_its_status() -> None:
    with pytest.raises(VoiceEngineError) as caught:
        asyncio.run(
            _client(lambda _: httpx.Response(404)).get_recording_link(f"{ENGINE}/a")
        )
    assert caught.value.status_code == 404


@pytest.mark.parametrize("call", [None, SimpleNamespace(recording_url=None)])
def test_missing_call_or_recording_is_404(monkeypatch: Any, call: Any) -> None:
    asked: list[Any] = []

    async def find(_session: Any, client_id: Any, _execution_id: str) -> Any:
        asked.append(client_id)
        return call

    monkeypatch.setattr(calls, "get_call_by_voice_id", find)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            calls.get_call_recording(
                "e1", SimpleNamespace(client_id="tenant-1"), None, None
            )  # type: ignore[arg-type]
        )
    assert caught.value.status_code == 404
    assert asked == ["tenant-1"]
