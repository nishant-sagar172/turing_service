"""Refinement of one call, its reported status and its place after completion,
with a fake session and a stubbed chat model: no database, no network.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import types
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from app.db.models import Call, CallAnalysis, ClientConfig
from app.services import call_sync
from app.services import refined_transcript as service
from app.transcript_agent import agent
from app.transcript_agent.config import TranscriptAgentSettings
from app.transcript_agent.schemas import RefinedTurn, RefinedTurns

TRANSCRIPT = "assistant: नमस्ते\nuser: हाँ"
REGIONAL = "ಸರಿ"


class _Result:
    def __init__(self, value: Any) -> None:
        self.value = value

    def scalar_one_or_none(self) -> Any:
        return self.value


class _Database:
    """One call row. Applies each UPDATE's values to it."""

    def __init__(self, call: Call) -> None:
        self.call = call
        self.open_sessions = 0
        self.updates: list[dict[str, Any]] = []

    def factory(self) -> _Database:
        return self

    def __call__(self) -> _Database:
        return self

    async def __aenter__(self) -> _Database:
        self.open_sessions += 1
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.open_sessions -= 1

    async def get(self, _model: type, _key: uuid.UUID) -> Call:
        return self.call

    async def execute(self, statement: Any) -> _Result:
        if statement.is_update:
            params = statement.compile(dialect=postgresql.dialect()).params
            values = {
                key: params[key]
                for key in ("refined_transcript", "notified_at")
                if key in params
            }
            self.updates.append(values)
            for key, value in values.items():
                setattr(self.call, key, value)
        return _Result(self.call if statement.is_select else self.call.id)

    async def commit(self) -> None:
        return None


class _Model:
    def __init__(self, database: _Database) -> None:
        self.database = database
        self.requests = 0
        self.sessions_open_during_request: list[int] = []
        self.error: Exception | None = None
        self.release: asyncio.Event | None = None
        self.answer: RefinedTurns | None = None

    def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _Model:
        return self

    async def ainvoke(self, messages: list[tuple[str, str]]) -> RefinedTurns:
        self.requests += 1
        self.sessions_open_during_request.append(self.database.open_sessions)
        if self.release:
            await self.release.wait()
        if self.error:
            raise self.error
        if self.answer:
            return self.answer
        return RefinedTurns(
            turns=[
                RefinedTurn(number=turn["number"], regional=REGIONAL, english="Okay")
                for turn in json.loads(messages[1][1].splitlines()[-1])
            ]
        )


def _call(**overrides: Any) -> Call:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "client_id": uuid.uuid4(),
        "status": "completed",
        "transcript": TRANSCRIPT,
        "created_at": datetime.now(timezone.utc),
        "refined_transcript": None,
        "notified_at": None,
    }
    values.update(overrides)
    return Call(agent_id="agent-1", **values)


def _config(
    language: str | None = "kn", webhook_url: str | None = None
) -> ClientConfig:
    return ClientConfig(
        settings={"transcript_language": language},
        webhook_url=webhook_url,
        google_api_key_enc="the client's key",
    )


def _settings() -> TranscriptAgentSettings:
    return TranscriptAgentSettings(
        transcript_agent_model="google_genai:test",
        transcript_agent_timeout_seconds=30,
    )


class _World:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, call: Call, config: ClientConfig | None
    ) -> None:
        self.call = call
        self.config = config
        self.database = _Database(call)
        self.model = _Model(self.database)
        self.settings = _settings()

        async def get_config(*_args: Any) -> ClientConfig | None:
            return self.config

        monkeypatch.setattr(service, "get_session_factory", self.database.factory)
        monkeypatch.setattr(service.client_settings, "get", get_config)
        monkeypatch.setattr(
            service, "get_transcript_agent_settings", lambda: self.settings
        )
        monkeypatch.setattr(
            service.client_settings, "decrypt", lambda stored, _key: stored
        )
        self.keys_used: list[str] = []

        def chat_model(_name: str, api_key: str, *_args: Any) -> _Model:
            self.keys_used.append(api_key)
            return self.model

        monkeypatch.setattr(agent, "_chat_model", chat_model)

    async def refine(self) -> None:
        await service.refine_call(self.call.id)

    def status(self) -> str:
        return service.describe_refinement(self.call, self.config)[1]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(monkeypatch, _call(), _config())


@pytest.mark.asyncio
async def test_connected_call_gets_both_versions_and_pays_once(world: _World) -> None:
    await world.refine()
    await world.refine()

    refined, status = service.describe_refinement(world.call, world.config)
    assert status == "ready"
    assert refined is not None
    assert refined.model_dump() == {
        "language": "kn",
        "language_name": "Kannada",
        "lines": [
            {
                "speaker": speaker,
                "original": original,
                "regional": REGIONAL,
                "english": "Okay",
            }
            for speaker, original in (("agent", "नमस्ते"), ("patient", "हाँ"))
        ],
    }
    assert world.model.requests == 1
    assert world.model.sessions_open_during_request == [0]


@pytest.mark.parametrize(
    "config",
    [
        None,
        ClientConfig(settings=None),
        ClientConfig(settings={}),
        _config(None),
        _config("fr"),
    ],
    ids=["no-config", "no-settings", "no-key", "null", "unsupported"],
)
@pytest.mark.asyncio
async def test_no_language_makes_no_request(
    world: _World, config: ClientConfig | None
) -> None:
    world.config = config

    await world.refine()

    assert world.model.requests == 0
    assert world.database.updates == []
    assert world.status() == "off"


@pytest.mark.asyncio
async def test_missing_api_key_warns_and_uses_no_attempt(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    assert world.config is not None
    world.config.google_api_key_enc = None

    with caplog.at_level(logging.WARNING):
        await world.refine()

    assert world.model.requests == 0
    assert world.database.updates == []
    assert "google_api_key is not set" in caplog.text


@pytest.mark.asyncio
async def test_the_model_is_called_with_the_clients_own_key(world: _World) -> None:
    await world.refine()

    assert world.keys_used == ["the client's key"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "busy"},
        {"status": "no-answer"},
        {"transcript": None},
        {"transcript": ""},
        {"transcript": "no speaker here"},
        {"transcript": "user:\nassistant:"},
    ],
)
@pytest.mark.asyncio
async def test_call_with_nothing_to_translate_makes_no_request(
    world: _World, overrides: dict[str, Any]
) -> None:
    for key, value in overrides.items():
        setattr(world.call, key, value)

    await world.refine()

    assert world.model.requests == 0
    assert world.status() == "off"


def _end_cooldown(world: _World) -> None:
    stored = world.call.refined_transcript
    assert stored is not None
    failed_at = datetime.now(timezone.utc) - timedelta(minutes=6)
    world.call.refined_transcript = {**stored, "failed_at": failed_at.isoformat()}


@pytest.mark.asyncio
async def test_failures_stop_after_three_attempts_and_store_no_lines(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    world.model.error = RuntimeError(f"model rejected: {TRANSCRIPT}")
    seen = []

    with caplog.at_level(logging.DEBUG):
        for _ in range(5):
            await world.refine()
            stored = world.call.refined_transcript
            assert stored is not None
            assert stored["failed_at"]
            seen.append((stored["attempts"], stored["lines"], world.status()))
            _end_cooldown(world)

    assert seen == [
        (1, None, "pending"),
        (2, None, "pending"),
        (3, None, "failed"),
        (3, None, "failed"),
        (3, None, "failed"),
    ]
    assert world.model.requests == 3
    assert "RuntimeError" in caplog.text
    assert "नमस्ते" not in caplog.text


@pytest.mark.asyncio
async def test_a_failure_blocks_the_next_attempt_for_five_minutes(
    world: _World,
) -> None:
    world.model.error = TimeoutError()
    await world.refine()
    await world.refine()

    assert world.model.requests == 1
    assert world.status() == "pending"


@pytest.mark.asyncio
async def test_retry_after_a_failure_can_succeed(world: _World) -> None:
    world.model.error = TimeoutError()
    await world.refine()
    world.model.error = None
    _end_cooldown(world)

    await world.refine()

    assert world.model.requests == 2
    assert world.status() == "ready"


@pytest.mark.asyncio
async def test_rejected_answer_logs_the_reason(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    world.model.answer = RefinedTurns(turns=[])

    await world.refine()

    assert "turn numbers do not match" in caplog.text
    assert "नमस्ते" not in caplog.text


@pytest.mark.parametrize("transcript", ["no speaker here", "user:\nassistant:"])
@pytest.mark.asyncio
async def test_transcript_without_spoken_turns_is_marked_as_nothing_to_do(
    world: _World, transcript: str
) -> None:
    world.call.transcript = transcript

    await world.refine()

    assert world.call.refined_transcript == {"lines": []}
    assert world.model.requests == 0
    assert world.status() == "off"


def _claim(age: timedelta, attempts: int = 1) -> dict[str, Any]:
    started = datetime.now(timezone.utc) - age
    return {"attempts": attempts, "refined_at": started.isoformat(), "lines": None}


@pytest.mark.asyncio
async def test_attempt_still_running_is_not_paid_again(world: _World) -> None:
    world.call.refined_transcript = _claim(timedelta(seconds=1))

    await world.refine()

    assert world.model.requests == 0


@pytest.mark.asyncio
async def test_attempt_lost_in_a_crash_is_retried(world: _World) -> None:
    world.call.refined_transcript = _claim(timedelta(hours=1))

    await world.refine()

    assert world.status() == "ready"


def test_last_attempt_still_running_is_not_yet_failed(world: _World) -> None:
    world.call.refined_transcript = _claim(timedelta(seconds=1), attempts=3)
    assert world.status() == "pending"

    world.call.refined_transcript = _claim(timedelta(hours=1), attempts=3)
    assert world.status() == "failed"


@pytest.mark.parametrize(
    ("created", "updated", "expected"),
    [
        (timedelta(hours=23), timedelta(hours=23, minutes=59), "pending"),
        (timedelta(hours=25), timedelta(hours=24, minutes=1), "off"),
        (timedelta(days=3), timedelta(), "pending"),
        (timedelta(days=6, hours=23), timedelta(), "pending"),
        (timedelta(days=8), timedelta(), "off"),
    ],
)
def test_pending_only_inside_the_recovery_window(
    world: _World, created: timedelta, updated: timedelta, expected: str
) -> None:
    now = datetime.now(timezone.utc)
    world.call.created_at = now - created
    world.call.updated_at = now - updated

    assert world.status() == expected


def test_call_saved_before_this_feature_is_off(world: _World) -> None:
    world.call.created_at = datetime.now(timezone.utc) - timedelta(days=30)

    assert service.describe_refinement(world.call, world.config) == (None, "off")


@pytest.mark.asyncio
async def test_saved_lines_stay_ready_after_the_language_is_cleared(
    world: _World,
) -> None:
    await world.refine()
    world.config = _config(None)

    assert world.status() == "ready"


class _Completion:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, world: _World) -> None:
        self.world = world
        self.forwarded: list[Any] = []
        self.delivered = True

        world.call.analysis = CallAnalysis(model_used="openai/test")

        class Saved:
            async def execute(self, _statement: Any) -> Any:
                return types.SimpleNamespace(
                    one_or_none=lambda: (world.call, "hospital")
                )

        @contextlib.asynccontextmanager
        async def session() -> AsyncIterator[Saved]:
            yield Saved()

        async def forward(outcome: Any, **_kwargs: Any) -> bool:
            self.forwarded.append(outcome)
            return self.delivered

        async def update_call(_call_id: uuid.UUID, **values: Any) -> None:
            for name, value in values.items():
                setattr(world.call, name, value)

        @contextlib.asynccontextmanager
        async def locked(_name: str) -> AsyncIterator[bool]:
            yield True

        monkeypatch.setattr(call_sync, "_completion_semaphore", None)
        monkeypatch.setattr(call_sync, "try_lock", locked)
        monkeypatch.setattr(call_sync, "get_session_factory", lambda: session)
        monkeypatch.setattr(call_sync.outcome_notifier, "forward_outcome", forward)
        monkeypatch.setattr(call_sync, "_update_call", update_call)

    async def complete(self) -> set[asyncio.Task[Any]]:
        """Complete the call and return the background tasks it left running."""
        before = asyncio.all_tasks()
        settings: Any = types.SimpleNamespace(completion_concurrency=1)
        await asyncio.wait_for(
            call_sync.complete_call(self.world.call.id, settings), timeout=5
        )
        return asyncio.all_tasks() - before


@pytest.mark.parametrize("webhook_url", ["https://client.test/hook", None])
@pytest.mark.asyncio
async def test_completion_does_not_wait_for_refinement(
    monkeypatch: pytest.MonkeyPatch, world: _World, webhook_url: str | None
) -> None:
    world.config = _config(webhook_url=webhook_url)
    world.model.release = asyncio.Event()
    completion = _Completion(monkeypatch, world)

    background = await completion.complete()

    assert len(completion.forwarded) == (1 if webhook_url else 0)
    assert world.call.notified_at is not None
    assert world.status() != "ready"

    world.model.release.set()
    await asyncio.gather(*background)
    assert world.status() == "ready"


@pytest.mark.parametrize("webhook_url", ["https://client.test/hook", None])
@pytest.mark.asyncio
async def test_refinement_failure_leaves_the_outcome_untouched(
    monkeypatch: pytest.MonkeyPatch, world: _World, webhook_url: str | None
) -> None:
    world.config = _config(webhook_url=webhook_url)
    world.model.error = RuntimeError("model down")
    completion = _Completion(monkeypatch, world)

    background = await completion.complete()
    notified_at = world.call.notified_at
    await asyncio.gather(*background)

    assert world.model.requests == 1
    assert notified_at is not None
    assert world.call.notified_at == notified_at
    assert len(completion.forwarded) == (1 if webhook_url else 0)


@pytest.mark.asyncio
async def test_call_is_refined_even_when_delivery_fails(
    monkeypatch: pytest.MonkeyPatch, world: _World
) -> None:
    world.config = _config(webhook_url="https://client.test/hook")
    completion = _Completion(monkeypatch, world)
    completion.delivered = False

    await asyncio.gather(*await completion.complete())

    assert world.call.notified_at is None
    assert world.status() == "ready"


@pytest.mark.asyncio
async def test_rejected_answers_are_asked_again_at_once_up_to_three_times(
    world: _World,
) -> None:
    world.model.answer = RefinedTurns(turns=[])

    await world.refine()
    await world.refine()

    assert world.model.requests == 3
    assert world.status() == "failed"


@pytest.mark.asyncio
async def test_good_answer_after_a_rejected_one_is_saved(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer_well = world.model.ainvoke

    async def bad_then_good(messages: list[tuple[str, str]]) -> RefinedTurns:
        answer = await answer_well(messages)
        return RefinedTurns(turns=[]) if world.model.requests == 1 else answer

    monkeypatch.setattr(world.model, "ainvoke", bad_then_good)

    await world.refine()

    assert world.model.requests == 2
    assert world.status() == "ready"
