"""The AI also says what a call came to in the centre's own lists, sent by Kalaam."""

from __future__ import annotations

import json
import types
import uuid
from datetime import date
from typing import Any

import pytest

from app.db.models import Batch, Call, Client
from app.services import analysis as analysis_service
from app.services import client_settings
from app.services.analysis_prompt import build_system_prompt, build_tool_schema
from app.services.outcome_notifier import build_outcome
from app.services.setup_choice import SetupLists, chosen

CENTER = uuid.uuid4()
DATA: dict[str, Any] = {
    "task_types": [
        {"code": "lab_test", "name": "Lab test", "description": "Blood tests."},
        {"code": "referral", "name": "Referral", "allow_booking": False},
    ],
    "outcomes": [
        {
            "code": "lost",
            "name": "Lost",
            "outcomes": [
                {
                    "code": "not_interested",
                    "name": "Not interested",
                    "reasons": [{"code": "high_cost", "name": "Cost high"}],
                }
            ],
        },
        {
            "code": "escalate",
            "name": "Escalated",
            "outcomes": [{"code": "emergency", "name": "Emergency", "reasons": []}],
        },
    ],
    "escalation_types": [
        {"code": "emergency", "name": "Emergency", "description": "Life at risk."}
    ],
}
LISTS = SetupLists(DATA["task_types"], DATA["outcomes"], DATA["escalation_types"])


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        (
            ("lab_test", "not_interested", "high_cost"),
            {
                "task_type": "lab_test",
                "outcome": "not_interested",
                "reason": "high_cost",
            },
        ),
        # A reason of another outcome, or a code the centre does not have, is not kept.
        ((None, "emergency", "high_cost"), {"outcome": "emergency"}),
        (("xray", "gone", "high_cost"), None),
        ((None, None, None), None),
    ],
)
def test_only_what_the_centre_has_is_kept(answer: Any, kept: Any) -> None:
    names = ("setup_task_type", "setup_outcome", "setup_reason")
    assert chosen(dict(zip(names, answer)), LISTS, _day) == kept


def _day(value: Any) -> date | None:
    return date.fromisoformat(value) if value else None


def _other(task_type: Any, outcome: Any, reason: Any = None, day: Any = None) -> Any:
    return {
        "task_type": task_type,
        "outcome": outcome,
        "reason": reason,
        "follow_up_date": day,
    }


@pytest.mark.parametrize(
    ("others", "kept"),
    [
        (
            [_other("referral", "not_interested", "high_cost", "2027-01-09")],
            [
                {
                    "task_type": "referral",
                    "outcome": "not_interested",
                    "reason": "high_cost",
                    "follow_up_date": "2027-01-09",
                }
            ],
        ),
        ([_other("lab_test", "not_interested")], None),  # the call's own care
        ([_other("referral", "emergency")], None),  # the whole call's outcome only
        ([_other(None, "not_interested")], None),
        ([_other("xray", "not_interested")], None),
        ([_other("referral", "not_interested")] * 2, None),
        ([], None),
        (None, None),
    ],
)
def test_other_care_is_kept_only_when_it_is_clear(others: Any, kept: Any) -> None:
    answer = {"setup_task_type": "lab_test", "setup_other_tasks": others}
    found = chosen(answer, LISTS, _day)
    assert found == {"task_type": "lab_test", **({"others": kept} if kept else {})}


@pytest.mark.parametrize(
    ("asked", "kept"),
    [
        (
            [
                {"task_type": "lab_test", "at_home": False},
                {"task_type": "lab_test", "at_home": True},
            ],
            [{"task_type": "lab_test", "at_home": True}],
        ),
        ([{"task_type": "referral", "at_home": False}], None),  # settled on the call
        ([{"task_type": "xray", "at_home": False}, {"task_type": None}, "x"], None),
        (None, None),
    ],
)
def test_care_asked_for_is_kept_from_the_centres_list(asked: Any, kept: Any) -> None:
    answer = {
        "setup_outcome": "emergency",
        "setup_other_tasks": [_other("referral", "not_interested")],
        "setup_asked_for": asked,
    }
    found = chosen(answer, LISTS, _day)
    assert found is not None
    assert found.get("asked") == kept


async def _analysed(monkeypatch: Any, data: dict[str, Any] | None) -> tuple[Any, Any]:
    sent: dict[str, Any] = {}

    async def master_data(_client: Any, center_id: Any, kind: str) -> Any:
        assert center_id == CENTER
        return (data or {}).get(kind)

    async def answer(
        _key: str, _model: str, system: str, _user: str, schema: dict[str, Any]
    ) -> dict[str, Any]:
        sent.update(system=system, schema=schema["input_schema"])
        return {
            "call_outcome": "declined",
            "setup_task_type": "lab_test",
            "setup_outcome": "not_interested",
            "setup_reason": "high_cost",
        }

    monkeypatch.setattr(client_settings, "master_data", master_data)
    monkeypatch.setattr(client_settings, "required_secret", lambda *_: "k")
    monkeypatch.setattr(analysis_service, "_call_openai", answer)
    call = Call(id=uuid.uuid4(), client_id=uuid.uuid4(), transcript="user: too costly")
    call.batch = Batch(center_id=CENTER)
    config = Client(
        analysis_llm_provider="openai",
        analysis_llm_model="m",
        analysis_max_attempts=1,
        analysis_max_tokens=10,
    )
    return await analysis_service.classify_transcript(call, "opd", config), sent


@pytest.mark.asyncio
async def test_the_ai_chooses_from_the_centres_lists(monkeypatch: Any) -> None:
    fields, sent = await _analysed(monkeypatch, DATA)
    assert fields["setup_choice"] == {
        "task_type": "lab_test",
        "outcome": "not_interested",
        "reason": "high_cost",
    }
    assert sent["system"].startswith(build_system_prompt("opd"))
    for line in (
        "- not_interested: Not interested",
        "    - high_cost: Cost high",
        "- emergency: Emergency. Life at risk.",
        "- referral: Referral. Never booked.",
    ):
        assert f"\n{line}\n" in f"{sent['system']}\n"
    # A strict schema names every field as required.
    assert set(sent["schema"]["required"]) == set(sent["schema"]["properties"])
    json.dumps(sent["schema"])


@pytest.mark.asyncio
async def test_a_centre_with_no_lists_is_read_as_before(monkeypatch: Any) -> None:
    fields, sent = await _analysed(monkeypatch, None)
    assert fields["setup_choice"] is None
    assert sent["system"] == build_system_prompt("opd")
    assert sent["schema"] == build_tool_schema("opd")["input_schema"]


@pytest.mark.asyncio
async def test_kalaam_is_sent_the_choice(monkeypatch: Any) -> None:
    fields, _ = await _analysed(monkeypatch, DATA)
    analysis = await analysis_service.save_analysis(
        types.SimpleNamespace(add=lambda _: None, flush=_nothing),  # type: ignore[arg-type]
        Call(id=uuid.uuid4(), client_id=uuid.uuid4()),
        None,
        fields,
    )
    sent = build_outcome(Call(id=uuid.uuid4()), None, analysis, customer_id="c")
    assert sent["analysis"]["setup_choice"] == fields["setup_choice"]


async def _nothing() -> None:
    return None
