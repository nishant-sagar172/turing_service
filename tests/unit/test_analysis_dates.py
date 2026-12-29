"""Acceptance tests T1-T7: analysis date / reason capture. No DB, no network."""

from __future__ import annotations

import importlib.util
import json
import types
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.db.models import Call, CallAnalysis, ClientConfig
from app.schemas.analysis import CallAnalysisResult
from app.services import analysis as analysis_service
from app.services import analysis_prompt
from app.services.outcome_notifier import build_outcome

CREATED_AT = datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc)  # IST: 2026-12-15
CALL_DATE = date(2026, 12, 15)
KEYS = (
    "follow_up_date",
    "appointment_date",
    "appointment_time",
    "not_interested_reason",
)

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
        self.sent: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.sent = kwargs
        block = types.SimpleNamespace(
            type="tool_use", name="classify_call", input=self._input
        )
        return types.SimpleNamespace(content=[block], stop_reason="tool_use")


def _config() -> ClientConfig:
    return ClientConfig(
        analysis_llm_provider="anthropic",
        analysis_llm_model="m",
        analysis_llm_api_key_enc="k",
        analysis_max_tokens=2048,
        analysis_max_attempts=1,
        analysis_retry_delay_seconds=0,
        default_workflow_code="opd",
    )


@pytest.fixture(autouse=True)
def _own_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        analysis_service.client_settings, "decrypt", lambda stored, _key: stored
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
    monkeypatch: pytest.MonkeyPatch, llm: dict[str, Any], call: Call | None = None
) -> tuple[CallAnalysis, _Messages]:
    messages = _Messages({**BASE, **llm})
    client = types.SimpleNamespace(messages=messages)
    monkeypatch.setattr(analysis_service, "_get_anthropic_client", lambda _k: client)
    result = await analysis_service.analyze_call(
        _FakeSession(),  # type: ignore[arg-type]
        call or _call(),
        _config(),
    )
    assert result is not None
    return result, messages


# T1
@pytest.mark.asyncio
async def test_llm_input_starts_with_ist_call_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, messages = await _analyze(monkeypatch, {})

    content = messages.sent["messages"][0]["content"]
    assert content.startswith("CALL DATE (IST): 2026-12-15 (Tuesday)")


# T2
def test_tool_schema_has_four_required_nullable_fields() -> None:
    schema = analysis_prompt.build_tool_schema(None)["input_schema"]

    for key in KEYS:
        assert key in schema["required"]
    for key in KEYS[:3]:
        assert set(schema["properties"][key]["type"]) == {"string", "null"}
    reason = schema["properties"]["not_interested_reason"]["anyOf"]
    assert reason[1] == {"type": "null"}
    assert reason[0]["type"] == "string"
    assert set(reason[0]["enum"]) == {
        "cost",
        "distance",
        "done_elsewhere",
        "doctor_preference",
        "not_needed",
        "recovered",
        "other",
    }


# T3
@pytest.mark.asyncio
async def test_valid_booking_fields_are_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    a, _ = await _analyze(
        monkeypatch,
        {
            "call_outcome": "scheduled_booking",
            "follow_up_date": "2026-12-20",
            "appointment_date": "2026-12-22",
            "appointment_time": "09:30",
        },
    )

    assert a.follow_up_date == date(2026, 12, 20)
    assert a.appointment_date == date(2026, 12, 22)
    assert a.appointment_time == "09:30"


@pytest.mark.asyncio
async def test_call_date_itself_and_366_days_ahead_are_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    last = (CALL_DATE + timedelta(days=366)).isoformat()
    a, _ = await _analyze(monkeypatch, {"follow_up_date": last})
    assert a.follow_up_date == CALL_DATE + timedelta(days=366)

    b, _ = await _analyze(monkeypatch, {"follow_up_date": "2026-12-15"})
    assert b.follow_up_date == CALL_DATE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        "2026-12-14",  # before IST call date (though equal to UTC date)
        "2020-01-01",
        (CALL_DATE + timedelta(days=367)).isoformat(),
        "next monday",
        "15/12/2026",
        "",
        20261220,
    ],
)
async def test_invalid_dates_become_null_without_failing(
    monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    a, _ = await _analyze(
        monkeypatch,
        {
            "call_outcome": "scheduled_booking",
            "follow_up_date": value,
            "appointment_date": value,
        },
    )

    assert a.follow_up_date is None
    assert a.appointment_date is None
    assert a.call_outcome == "scheduled_booking"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["24:00", "9:30", "12:60", "12-30", "noon", "", 930])
async def test_invalid_times_become_null(
    monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    a, _ = await _analyze(
        monkeypatch, {"call_outcome": "scheduled_booking", "appointment_time": value}
    )
    assert a.appointment_time is None


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["00:00", "23:59", "10:00"])
async def test_boundary_times_are_accepted(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    a, _ = await _analyze(
        monkeypatch, {"call_outcome": "scheduled_booking", "appointment_time": value}
    )
    assert a.appointment_time == value


# T4
@pytest.mark.asyncio
async def test_appointment_fields_null_unless_scheduled_booking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _ = await _analyze(
        monkeypatch,
        {
            "call_outcome": "follow_up",
            "appointment_date": "2026-12-22",
            "appointment_time": "09:30",
            "follow_up_date": "2026-12-22",
        },
    )

    assert a.appointment_date is None
    assert a.appointment_time is None
    assert a.follow_up_date == date(2026, 12, 22)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["declined", "done_elsewhere"])
async def test_reason_kept_for_declined_and_done_elsewhere(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    a, _ = await _analyze(
        monkeypatch, {"call_outcome": outcome, "not_interested_reason": "cost"}
    )
    assert a.not_interested_reason == "cost"


@pytest.mark.asyncio
async def test_reason_null_for_other_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    a, _ = await _analyze(
        monkeypatch,
        {"call_outcome": "follow_up", "not_interested_reason": "cost"},
    )
    assert a.not_interested_reason is None


@pytest.mark.asyncio
async def test_reason_outside_enum_becomes_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _ = await _analyze(
        monkeypatch,
        {"call_outcome": "declined", "not_interested_reason": "too_busy"},
    )
    assert a.not_interested_reason == "other"
    assert a.call_outcome == "declined"


# T5
@pytest.mark.parametrize("status", ["completed", "no-answer"])
def test_status_only_path_gives_null_fields(status: str) -> None:
    a = CallAnalysis(
        **analysis_service.classify_status(_call(status=status, transcript=None), "opd")
    )

    for key in KEYS:
        assert getattr(a, key) is None


# T6
def test_build_outcome_serialises_iso_strings_and_keeps_existing_keys() -> None:
    call = _call()
    a = CallAnalysis(
        call_outcome="scheduled_booking",
        summary="s",
        reason="r",
        requests=[],
        follow_up_date=date(2026, 12, 20),
        appointment_date=date(2026, 12, 22),
        appointment_time="09:30",
        not_interested_reason=None,
        model_used="m",
    )

    block = build_outcome(call, None, a, customer_id="c")["analysis"]

    assert block["follow_up_date"] == "2026-12-20"
    assert block["appointment_date"] == "2026-12-22"
    assert block["appointment_time"] == "09:30"
    assert block["not_interested_reason"] is None
    for key in (
        "summary",
        "reason",
        "requests",
        "urgency",
        "confidence",
        "symptoms_reported",
        "call_outcome",
        "model_used",
        "analyzed_at",
    ):
        assert key in block
    json.dumps(block)


def test_build_outcome_nulls_when_dates_absent() -> None:
    a = CallAnalysis(call_outcome="no_output", summary="s", reason="r", requests=[])

    block = build_outcome(_call(), None, a, customer_id="c")["analysis"]

    for key in KEYS:
        assert block[key] is None


def test_call_analysis_result_exposes_new_fields() -> None:
    a = CallAnalysis(
        id=uuid.uuid4(),
        call_id=uuid.uuid4(),
        call_outcome="declined",
        summary="s",
        reason="r",
        requests=[],
        follow_up_date=date(2026, 12, 20),
        appointment_date=None,
        appointment_time=None,
        not_interested_reason="other",
        model_used="m",
        analyzed_at=None,
    )

    result = CallAnalysisResult.from_model(a)

    assert result.follow_up_date == date(2026, 12, 20)
    assert result.not_interested_reason == "other"
    assert result.appointment_date is None
    assert result.appointment_time is None


# T7
def _load_migration() -> Any:
    path = (
        Path(__file__).resolve().parents[2] / "alembic/versions/0020_analysis_dates.py"
    )
    spec = importlib.util.spec_from_file_location("mig0020", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_revision_chain() -> None:
    mig = _load_migration()

    assert mig.down_revision == "0019_kalaam_dispositions"
    assert mig.revision == "0020_analysis_dates"


def test_migration_adds_four_nullable_columns_and_downgrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mig = _load_migration()
    added: list[tuple[str, Any]] = []
    dropped: list[tuple[str, str]] = []
    monkeypatch.setattr(mig.op, "add_column", lambda t, c: added.append((t, c)))
    monkeypatch.setattr(mig.op, "drop_column", lambda t, c: dropped.append((t, c)))

    mig.upgrade()
    mig.downgrade()

    assert {c.name for _, c in added} == set(KEYS)
    assert all(t == "call_analysis" and c.nullable for t, c in added)
    assert {c for _, c in dropped} == set(KEYS)
