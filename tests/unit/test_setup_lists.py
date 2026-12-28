"""A centre's lists from Kalaam's Setup: what is accepted."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.setup_lists import SetupListsUpdate


def _body(**changes: Any) -> dict[str, Any]:
    outcome = {
        "code": "booking",
        "name": "Booked",
        "reasons": [{"code": "scheduled", "name": "Scheduled"}],
    }
    return {
        "read_at": "2026-12-28T10:00:00+00:00",
        "task_types": [{"code": "lab_test", "name": "Lab Test"}],
        "outcome_groups": [{"code": "booked", "name": "Booked", "outcomes": [outcome]}],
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


@pytest.mark.parametrize(
    "changes",
    [
        {"task_types": []},
        {"outcome_groups": []},
        {"task_types": [{"code": "", "name": "Lab Test"}]},
        {"read_at": "2026-12-28T10:00:00"},
    ],
)
def test_empty_lists_and_a_time_without_its_zone_are_refused(
    changes: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        SetupListsUpdate.model_validate(_body(**changes))
