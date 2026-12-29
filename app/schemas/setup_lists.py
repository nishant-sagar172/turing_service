"""What a centre has in Kalaam's Setup (PUT /v1/setup-lists). The WhatsApp service keeps the
same (whatsapp-integration-backend app/clients/setup_lists.py): change both together."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

Weekday = Literal[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
]
_TIME = r"^([01]\d|2[0-3]):[0-5]\d$"


class SetupItem(BaseModel):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)


class SetupTaskType(SetupItem):
    description: str = ""


class SetupEscalationType(SetupItem):
    """What a patient's WhatsApp message is raised as."""

    # Empty: one of the types every hospital is given; its name says it all.
    description: str = ""


class SetupOutcome(SetupItem):
    reasons: list[SetupItem] = []


class SetupOutcomeGroup(SetupItem):
    outcomes: list[SetupOutcome]


class SetupHospital(BaseModel):
    name: str = Field(min_length=1)
    phone: str = ""
    email: str = ""
    address: dict[str, Any] = {}


class SetupHours(BaseModel):
    start: str = Field(pattern=_TIME)
    end: str = Field(pattern=_TIME)


class SetupCenter(BaseModel):
    name: str = Field(min_length=1)
    phone: str = ""
    email: str = ""
    # A weekday left out has no hours in Kalaam; none at all: hours not known.
    operating_hours: dict[Weekday, SetupHours] = {}


class SetupListsUpdate(BaseModel):
    """The whole of the centre's Setup, only what is in use. No list is empty: a centre
    always has some of each, so an empty list is a mistake that must not wipe them."""

    read_at: AwareDatetime
    hospital: SetupHospital
    center: SetupCenter
    pathways: list[SetupItem] = Field(min_length=1)
    task_types: list[SetupTaskType] = Field(min_length=1)
    outcome_groups: list[SetupOutcomeGroup] = Field(min_length=1)
    escalation_types: list[SetupEscalationType] = Field(min_length=1)


class SetupListsSaved(BaseModel):
    # False: a newer reading was already here, so nothing changed.
    saved: bool
