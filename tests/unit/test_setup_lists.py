"""A centre's lists from Kalaam's Setup: what is accepted."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.setup_lists import SetupListsUpdate


_HOURS = {"start": "08:00", "end": "18:00"}


def _body(**changes: Any) -> dict[str, Any]:
    outcome = {
        "code": "booking",
        "name": "Booked",
        "reasons": [{"code": "scheduled", "name": "Scheduled"}],
    }
    return {
        "read_at": "2026-12-28T10:00:00+00:00",
        "hospital": {"name": "Test Hospital"},
        "center": {"name": "Main"},
        "pathways": [{"code": "opd", "name": "OPD"}],
        "task_types": [{"code": "lab_test", "name": "Lab Test"}],
        "outcome_groups": [{"code": "booked", "name": "Booked", "outcomes": [outcome]}],
        "escalation_types": [{"code": "lab_test", "name": "Lab Test"}],
        **changes,
    }


def test_the_lists_are_kept_as_sent() -> None:
    lists = SetupListsUpdate.model_validate(_body())
    assert lists.task_types[0].model_dump() == {
        "code": "lab_test",
        "name": "Lab Test",
        "description": "",
    }
    assert lists.outcome_groups[0].outcomes[0].reasons[0].name == "Scheduled"
    assert lists.escalation_types[0].name == "Lab Test"


def test_details_are_kept_as_sent() -> None:
    center = {
        "name": "Main",
        "phone": "1",
        "email": "",
        "operating_hours": {"monday": _HOURS},
    }
    lists = SetupListsUpdate.model_validate(
        _body(center=center, pathways=[{"code": "opd", "name": "OPD"}])
    )
    assert lists.model_dump()["center"] == center
    assert lists.model_dump()["pathways"] == [{"code": "opd", "name": "OPD"}]
    assert lists.hospital.address == {}


@pytest.mark.parametrize(
    "changes",
    [
        {"task_types": []},
        {"outcome_groups": []},
        {"task_types": [{"code": "", "name": "Lab Test"}]},
        {"read_at": "2026-12-28T10:00:00"},
        {"pathways": []},
        {"escalation_types": []},
        {"hospital": None},
        {"hospital": {"name": ""}},
        {"center": {"name": "Main", "operating_hours": {"mon": _HOURS}}},
        {"center": {"name": "Main", "operating_hours": {"monday": {"start": "9am"}}}},
    ],
)
def test_empty_lists_and_malformed_details_are_refused(
    changes: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        SetupListsUpdate.model_validate(_body(**changes))
