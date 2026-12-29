"""Analysis care-loop fields: schema, validation, payload, API model, migration."""

from __future__ import annotations

import importlib.util
import types
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.db.models import Call, CallAnalysis, ClientConfig
from app.schemas.analysis import CallAnalysisResult
from app.services import analysis as analysis_service
from app.services import analysis_prompt
from app.services.outcome_notifier import build_outcome

CREATED_AT = datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc)  # 2026-12-15 01:30 IST
IST = timezone(timedelta(minutes=330))
NEW_KEYS = (
    "callback_at",
    "preferred_appointment_at",
    "preferred_doctor",
    "reschedule_requested",
    "reschedule_to",
    "deceased_reported",
    "estimate_amount",
)
DATETIME_KEYS = ("callback_at", "preferred_appointment_at", "reschedule_to")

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
    "callback_at": None,
    "preferred_appointment_at": None,
    "preferred_doctor": None,
    "reschedule_requested": False,
    "reschedule_to": None,
    "deceased_reported": False,
    "estimate_amount": None,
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
    monkeypatch: pytest.MonkeyPatch, llm: dict[str, Any]
) -> CallAnalysis:
    client = types.SimpleNamespace(messages=_Messages({**BASE, **llm}))
    monkeypatch.setattr(analysis_service, "_get_anthropic_client", lambda _k: client)
    result = await analysis_service.analyze_call(
        _FakeSession(),  # type: ignore[arg-type]
        _call(),
        _config(),
    )
    assert result is not None
    return result


def test_tool_schema_requires_new_fields_with_expected_types() -> None:
    schema = analysis_prompt.build_tool_schema(None)["input_schema"]

    for key in NEW_KEYS:
        assert key in schema["required"]
    for key in (*DATETIME_KEYS, "preferred_doctor"):
        assert set(schema["properties"][key]["type"]) == {"string", "null"}
    assert set(schema["properties"]["estimate_amount"]["type"]) == {"number", "null"}
    assert schema["properties"]["reschedule_requested"]["type"] == "boolean"
    assert schema["properties"]["deceased_reported"]["type"] == "boolean"


@pytest.mark.asyncio
@pytest.mark.parametrize("key", DATETIME_KEYS)
async def test_datetime_kept_and_normalised_to_ist(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    llm = {key: "2026-12-21T10:30:00Z", "reschedule_requested": True}
    a = await _analyze(monkeypatch, llm)

    assert getattr(a, key) == datetime(2026, 12, 21, 16, 0, tzinfo=IST)
    assert getattr(a, key).utcoffset() == timedelta(minutes=330)


@pytest.mark.asyncio
async def test_naive_datetime_is_read_as_ist(monkeypatch: pytest.MonkeyPatch) -> None:
    a = await _analyze(monkeypatch, {"callback_at": "2026-12-21T16:00:00"})

    assert a.callback_at == datetime(2026, 12, 21, 16, 0, tzinfo=IST)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", DATETIME_KEYS)
@pytest.mark.parametrize(
    "value",
    [
        None,
        "2026-12-14T10:00:00+05:30",  # before the call
        "2020-01-01T10:00:00+05:30",
        "2030-01-01T10:00:00+05:30",  # beyond the window
        "next friday",
        "2026-13-45T10:00:00",
        12345,
    ],
)
async def test_datetime_null_when_missing_past_or_unparseable(
    monkeypatch: pytest.MonkeyPatch, key: str, value: Any
) -> None:
    a = await _analyze(monkeypatch, {key: value, "reschedule_requested": True})

    assert getattr(a, key) is None


@pytest.mark.asyncio
async def test_preferred_appointment_null_when_booked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = await _analyze(
        monkeypatch,
        {
            "call_outcome": "scheduled_booking",
            "preferred_appointment_at": "2026-12-21T10:00:00+05:30",
        },
    )

    assert a.preferred_appointment_at is None


@pytest.mark.asyncio
async def test_reschedule_to_null_unless_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = await _analyze(
        monkeypatch,
        {"reschedule_requested": False, "reschedule_to": "2026-12-21T10:00:00+05:30"},
    )

    assert a.reschedule_requested is False
    assert a.reschedule_to is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Dr. Sharma", "Dr. Sharma"),
        ("  Dr. Rao  ", "Dr. Rao"),
        ("x" * 300, "x" * 120),
        ("   ", None),
        ("", None),
        (None, None),
        (42, None),
    ],
)
async def test_preferred_doctor_parsing(
    monkeypatch: pytest.MonkeyPatch, value: Any, expected: str | None
) -> None:
    a = await _analyze(monkeypatch, {"preferred_doctor": value})

    assert a.preferred_doctor == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["reschedule_requested", "deceased_reported"])
@pytest.mark.parametrize(
    ("value", "expected"),
    [(True, True), (False, False), (None, False), ("true", False), (1, False)],
)
async def test_flags_parse_strictly(
    monkeypatch: pytest.MonkeyPatch, key: str, value: Any, expected: bool
) -> None:
    a = await _analyze(monkeypatch, {key: value})

    assert getattr(a, key) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (45000, 45000.0),
        (1250.5, 1250.5),
        (None, None),
        (0, None),
        (-10, None),
        (True, None),
        ("45000", None),
        (float("inf"), None),
        (float("nan"), None),
    ],
)
async def test_estimate_amount_parsing(
    monkeypatch: pytest.MonkeyPatch, value: Any, expected: float | None
) -> None:
    a = await _analyze(monkeypatch, {"estimate_amount": value})

    assert a.estimate_amount == expected


@pytest.mark.asyncio
async def test_missing_new_keys_default_to_null_and_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = {k: v for k, v in BASE.items() if k not in NEW_KEYS}
    client = types.SimpleNamespace(messages=_Messages(llm))
    monkeypatch.setattr(analysis_service, "_get_anthropic_client", lambda _k: client)

    a = await analysis_service.analyze_call(
        _FakeSession(),  # type: ignore[arg-type]
        _call(),
        _config(),
    )

    assert a is not None
    assert a.callback_at is None and a.preferred_appointment_at is None
    assert a.preferred_doctor is None and a.reschedule_to is None
    assert a.estimate_amount is None
    assert a.reschedule_requested is False and a.deceased_reported is False


def test_status_only_path_clears_new_fields() -> None:
    a = CallAnalysis(
        **analysis_service.classify_status(
            _call(status="no-answer", transcript=None), "opd"
        )
    )

    assert a.callback_at is None and a.estimate_amount is None
    assert a.reschedule_requested is False and a.deceased_reported is False


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", analysis_service.NOT_INTERESTED_REASONS)
async def test_reason_enum_values_kept(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    a = await _analyze(
        monkeypatch, {"call_outcome": "declined", "not_interested_reason": reason}
    )

    assert a.not_interested_reason == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["high_cost", "too_busy", 7, ""])
async def test_reason_outside_set_falls_back_to_other(
    monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    a = await _analyze(
        monkeypatch, {"call_outcome": "done_elsewhere", "not_interested_reason": value}
    )

    assert a.not_interested_reason == "other"


@pytest.mark.asyncio
async def test_reason_null_when_not_declined(monkeypatch: pytest.MonkeyPatch) -> None:
    a = await _analyze(monkeypatch, {"not_interested_reason": "cost"})

    assert a.not_interested_reason is None


def _analysis(**overrides: Any) -> CallAnalysis:
    return CallAnalysis(
        call_outcome="follow_up",
        disposition_status=None,
        sub_status=None,
        workflow_code=None,
        summary="s",
        reason="r",
        requests=[],
        **overrides,
    )


def test_build_outcome_serialises_new_fields_in_ist() -> None:
    row = _analysis(
        callback_at=datetime(2026, 12, 21, 10, 30, tzinfo=timezone.utc),
        preferred_appointment_at=None,
        preferred_doctor="Dr. Rao",
        reschedule_requested=True,
        reschedule_to=datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc),
        deceased_reported=False,
        estimate_amount=45000.0,
    )

    block = build_outcome(_call(), None, row, customer_id="c")["analysis"]

    assert block["callback_at"] == "2026-12-21T16:00:00+05:30"
    assert block["preferred_appointment_at"] is None
    assert block["preferred_doctor"] == "Dr. Rao"
    assert block["reschedule_requested"] is True
    assert block["reschedule_to"] == "2026-12-22T09:30:00+05:30"
    assert block["deceased_reported"] is False
    assert block["estimate_amount"] == 45000.0


def test_build_outcome_passes_none_for_legacy_rows() -> None:
    block = build_outcome(_call(), None, _analysis(), customer_id="c")["analysis"]

    for key in NEW_KEYS:
        assert block[key] is None


def test_from_model_carries_new_fields_in_ist() -> None:
    row = _analysis(
        callback_at=datetime(2026, 12, 21, 10, 30, tzinfo=timezone.utc),
        preferred_doctor="Dr. Rao",
        deceased_reported=True,
        estimate_amount=100.0,
    )

    result = CallAnalysisResult.from_model(row)

    assert result is not None
    assert result.callback_at == datetime(2026, 12, 21, 16, 0, tzinfo=IST)
    assert result.callback_at is not None
    assert result.callback_at.utcoffset() == timedelta(minutes=330)
    assert result.preferred_doctor == "Dr. Rao"
    assert result.deceased_reported is True
    assert result.estimate_amount == 100.0
    assert result.reschedule_to is None


def test_from_model_keeps_legacy_free_text_reason() -> None:
    result = CallAnalysisResult.from_model(
        _analysis(not_interested_reason="distance_problem")
    )

    assert result is not None
    assert result.not_interested_reason == "distance_problem"


def _load_migration() -> Any:
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/0022_analysis_care_loops.py"
    )
    spec = importlib.util.spec_from_file_location("mig0022", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_adds_nullable_columns_and_downgrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mig = _load_migration()
    added: list[tuple[str, Any]] = []
    dropped: list[tuple[str, str]] = []
    monkeypatch.setattr(mig.op, "add_column", lambda t, c: added.append((t, c)))
    monkeypatch.setattr(mig.op, "drop_column", lambda t, c: dropped.append((t, c)))

    mig.upgrade()
    mig.downgrade()

    assert mig.down_revision == "0021_analysis_do_not_call"
    assert mig.revision == "0022_analysis_care_loops"
    assert [(t, c.name, c.nullable) for t, c in added] == [
        ("call_analysis", name, True) for name in NEW_KEYS
    ]
    assert dropped == [("call_analysis", name) for name in reversed(NEW_KEYS)]
