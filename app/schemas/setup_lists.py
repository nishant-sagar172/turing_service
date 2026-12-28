"""A centre's lists from Kalaam's Setup (PUT /v1/setup-lists)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, Field


class SetupItem(BaseModel):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)


class SetupTaskType(SetupItem):
    description: str = ""


class SetupOutcome(SetupItem):
    reasons: list[SetupItem] = []


class SetupOutcomeGroup(SetupItem):
    outcomes: list[SetupOutcome]


class SetupListsUpdate(BaseModel):
    """The whole of the centre's lists, only what is in use. Never empty: a centre
    always has some of each, so an empty list is a mistake that must not wipe them."""

    read_at: AwareDatetime
    task_types: list[SetupTaskType] = Field(min_length=1)
    outcome_groups: list[SetupOutcomeGroup] = Field(min_length=1)


class SetupListsSaved(BaseModel):
    # False: a newer reading was already here, so nothing changed.
    saved: bool
