"""A centre's master data: what each endpoint accepts."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.schemas import master_data as schemas

READ_AT = "2026-12-30T10:00:00+00:00"
_HOURS = {"start": "08:00", "end": "18:00"}
_ITEM = {"code": "lab_test", "name": "Lab Test"}
_REASON = {"code": "scheduled", "name": "Scheduled"}
_OUTCOME = {"code": "booking", "name": "Booked", "reasons": [_REASON]}
_GROUP = {"code": "booked", "name": "Booked", "outcomes": [_OUTCOME]}
_TASK_TYPE = {
    **_ITEM,
    "description": "Blood",
    "allow_booking": True,
    "allow_sessions": False,
}
LISTS: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (schemas.PathwaysUpdate, _ITEM),
    (schemas.TaskTypesUpdate, _TASK_TYPE),
    (schemas.OutcomesUpdate, _GROUP),
    (schemas.EscalationTypesUpdate, {**_ITEM, "description": ""}),
]


@pytest.mark.parametrize("model, item", LISTS)
def test_a_list_is_kept_as_sent(model: type[BaseModel], item: dict[str, Any]) -> None:
    update = model.model_validate({"read_at": READ_AT, "items": [item]})
    assert update.model_dump(exclude={"read_at"}) == {"items": [item]}


def test_a_task_type_from_an_older_kalaam_has_its_ticks_not_known() -> None:
    update = schemas.TaskTypesUpdate.model_validate(
        {"read_at": READ_AT, "items": [_ITEM]}
    )
    kept = update.items[0]
    assert kept.allow_booking is None
    assert kept.allow_sessions is None


@pytest.mark.parametrize("model, item", LISTS)
@pytest.mark.parametrize(
    "changes",
    [
        {"items": []},
        {"items": [{"code": "", "name": "X"}]},
        {"read_at": "2026-12-30T10:00:00"},
    ],
)
def test_an_empty_or_malformed_list_is_refused(
    model: type[BaseModel], item: dict[str, Any], changes: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate({"read_at": READ_AT, "items": [item], **changes})


def test_details_are_kept_as_sent() -> None:
    center = {
        "name": "Main",
        "phone": "1",
        "email": "",
        "address": {"street": "1 Road", "city": "X", "state": "", "zip_code": ""},
        "operating_hours": {"monday": _HOURS},
        "contacts": {"billing": "Extension 204", "emergency": ""},
        "timings": {"visiting": "4 to 6 PM"},
        "links": {},
        "information": {"parking": "Gate 2"},
    }
    update = schemas.CenterDetailsUpdate.model_validate(
        {"read_at": READ_AT, "hospital": {"name": "Test"}, "center": center}
    )
    assert update.model_dump(exclude={"read_at"}) == {
        "hospital": {"name": "Test", "phone": "", "email": ""},
        "center": center,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"hospital": None},
        {"hospital": {"name": ""}},
        {"center": {"name": "Main", "operating_hours": {"mon": _HOURS}}},
        {"center": {"name": "Main", "operating_hours": {"monday": {"start": "9am"}}}},
    ],
)
def test_malformed_details_are_refused(changes: dict[str, Any]) -> None:
    body = {"read_at": READ_AT, "hospital": {"name": "T"}, "center": {"name": "M"}}
    with pytest.raises(ValidationError):
        schemas.CenterDetailsUpdate.model_validate({**body, **changes})
