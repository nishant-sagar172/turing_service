"""Analysis `do_not_call` flag: schema, parsing, payload, API model, migration."""

from __future__ import annotations

import importlib.util
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import pytest

from app.config import Settings
from app.db.models import Call, CallAnalysis
from app.schemas.analysis import CallAnalysisResult
from app.services import analysis as analysis_service
from app.services.outcome_notifier import build_outcome

CREATED_AT = datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc)

BASE: dict[str, Any] = {
    "reason": "r",
    "call_outcome": "follow_up",
    "summary": "s",
    "requests": [],
    "urgency": "low",
    "confidence": 0.9,
    "symptoms_reported": [],
    "follow_up_date": None,
    "appointment_date": None,
    "appointment_time": None,
    "not_interested_reason": None,
    "do_not_call": False,
}


class _FakeResult:
    def scalar_one_or_none(self) -> None:
        return None


class _FakeSession:
    async def execute(self, _statement: Any) -> _FakeResult:
        return _FakeResult()

    def add(self, _row: Any) -> None:
        return None

    async def flush(self) -> None:
        return None


class _Messages:
    def __init__(self, tool_input: dict[str, Any]) -> None:
        self._input = tool_input

    async def create(self, **_kwargs: Any) -> Any:
        block = types.SimpleNamespace(
            type="tool_use", name="classify_call", input=self._input
        )
        return types.SimpleNamespace(content=[block], stop_reason="tool_use")


def _settings() -> Settings:
    return cast(
        Settings,
        types.SimpleNamespace(
            llm_provider="anthropic",
            llm_model=None,
            anthropic_api_key="k",
            openai_api_key="k",
            encryption_key=None,
        ),
    )


def _call(status: str = "completed", transcript: str | None = "hello") -> Call:
    return Call(
        id=uuid.uuid4(),
        client_id=uuid.uuid4(),
        agent_id="a",
        batch_id=None,
        workflow_code=None,
        voice_call_id="e",
        contact_number="+919999999999",
        from_number="+918888888888",
        status=status,
        transcript=transcript,
        created_at=CREATED_AT,
    )


async def _analyze(
    monkeypatch: pytest.MonkeyPatch, llm: dict[str, Any]
) -> CallAnalysis:
    client = types.SimpleNamespace(messages=_Messages({**BASE, **llm}))
    monkeypatch.setattr(analysis_service, "_get_anthropic_client", lambda _k: client)
    result = await analysis_service.analyze_call(
        _FakeSession(),  # type: ignore[arg-type]
        _call(),
        _settings(),
    )
    assert result is not None
    return result


def test_tool_schema_has_required_boolean_do_not_call() -> None:
    schema = analysis_service._build_tool_schema(None)["input_schema"]

    assert schema["properties"]["do_not_call"]["type"] == "boolean"
    assert "do_not_call" in schema["required"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        (None, False),
        ("true", False),
        (1, False),
        ("yes", False),
    ],
)
async def test_do_not_call_parsing_is_strict(
    monkeypatch: pytest.MonkeyPatch, value: Any, expected: bool
) -> None:
    a = await _analyze(monkeypatch, {"do_not_call": value})

    assert a.do_not_call is expected


@pytest.mark.asyncio
async def test_missing_do_not_call_defaults_to_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = types.SimpleNamespace(
        messages=_Messages({k: v for k, v in BASE.items() if k != "do_not_call"})
    )
    monkeypatch.setattr(analysis_service, "_get_anthropic_client", lambda _k: client)

    a = await analysis_service.analyze_call(
        _FakeSession(),  # type: ignore[arg-type]
        _call(),
        _settings(),
    )

    assert a is not None and a.do_not_call is False


@pytest.mark.asyncio
async def test_status_only_path_gives_false() -> None:
    a = await analysis_service.classify_by_status(
        _FakeSession(),  # type: ignore[arg-type]
        _call(status="no-answer", transcript=None),
    )

    assert a is not None and a.do_not_call is False


def _analysis(do_not_call: bool | None) -> CallAnalysis:
    return CallAnalysis(
        call_outcome="declined",
        disposition_status=None,
        sub_status=None,
        workflow_code=None,
        summary="s",
        reason="r",
        requests=[],
        do_not_call=do_not_call,
    )


@pytest.mark.parametrize("value", [True, False, None])
def test_build_outcome_carries_do_not_call(value: bool | None) -> None:
    block = build_outcome(_call(), None, _analysis(value))["analysis"]

    assert block["do_not_call"] is value


@pytest.mark.parametrize("value", [True, False, None])
def test_from_model_carries_do_not_call(value: bool | None) -> None:
    result = CallAnalysisResult.from_model(_analysis(value))

    assert result is not None
    assert result.do_not_call is value


def _load_migration() -> Any:
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/0021_analysis_do_not_call.py"
    )
    spec = importlib.util.spec_from_file_location("mig0021", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_adds_nullable_boolean_and_downgrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mig = _load_migration()
    added: list[tuple[str, Any]] = []
    dropped: list[tuple[str, str]] = []
    monkeypatch.setattr(mig.op, "add_column", lambda t, c: added.append((t, c)))
    monkeypatch.setattr(mig.op, "drop_column", lambda t, c: dropped.append((t, c)))

    mig.upgrade()
    mig.downgrade()

    assert mig.down_revision == "0020_analysis_dates"
    assert mig.revision == "0021_analysis_do_not_call"
    assert [(t, c.name, c.nullable) for t, c in added] == [
        ("call_analysis", "do_not_call", True)
    ]
    assert dropped == [("call_analysis", "do_not_call")]
