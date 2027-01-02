"""A centre's master data (PUT /v1/master-data/...), each kind on its own. The WhatsApp
service takes the same (whatsapp-integration-backend app/clients/master_data.py): change
both together."""

from __future__ import annotations

from typing import Literal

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
    # Setup's two ticks: whether its tasks can be booked, and booked as recurring sessions. None: not
    # sent (a Kalaam older than them).
    allow_booking: bool | None = None
    allow_sessions: bool | None = None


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


class SetupHours(BaseModel):
    start: str = Field(pattern=_TIME)
    end: str = Field(pattern=_TIME)


class SetupAddress(BaseModel):
    street: str = ""
    city: str = ""
    state: str = ""
    zip_code: str = ""


class SetupCenter(BaseModel):
    name: str = Field(min_length=1)
    phone: str = ""
    email: str = ""
    address: SetupAddress = SetupAddress()
    # A weekday left out has no hours in Kalaam; none at all: hours not known.
    operating_hours: dict[Weekday, SetupHours] = {}
    # What patients ask about the centre, by name; "" where Kalaam has none.
    contacts: dict[str, str] = {}
    timings: dict[str, str] = {}
    links: dict[str, str] = {}
    information: dict[str, str] = {}


class MasterDataUpdate(BaseModel):
    """The whole of one kind, only what is in use. When it was read at its owner: an older
    reading never replaces a newer one. No list is empty: a centre always has some of
    each, so an empty list is a mistake that must not wipe them."""

    read_at: AwareDatetime


class CenterDetailsUpdate(MasterDataUpdate):
    hospital: SetupHospital
    center: SetupCenter


class PathwaysUpdate(MasterDataUpdate):
    items: list[SetupItem] = Field(min_length=1)


class TaskTypesUpdate(MasterDataUpdate):
    items: list[SetupTaskType] = Field(min_length=1)


class OutcomesUpdate(MasterDataUpdate):
    """The outcome groups with their outcomes, each with its reasons."""

    items: list[SetupOutcomeGroup] = Field(min_length=1)


class EscalationTypesUpdate(MasterDataUpdate):
    items: list[SetupEscalationType] = Field(min_length=1)


class MasterDataSaved(BaseModel):
    # False: a newer reading was already here, so nothing changed.
    saved: bool
