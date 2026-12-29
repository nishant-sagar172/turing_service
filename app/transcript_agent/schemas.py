from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

Speaker = Literal["agent", "patient"]


class RefinedTurn(BaseModel):
    number: int
    regional: str
    english: str


class RefinedTurns(BaseModel):
    """Structured output requested from the model."""

    turns: list[RefinedTurn]


class RefinedLine(BaseModel):
    speaker: Speaker
    original: str
    regional: str
    english: str
