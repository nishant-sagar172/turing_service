from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, field_validator

from app.transcript_agent.languages import LANGUAGES


class MeResponse(BaseModel):
    client_id: uuid.UUID
    name: str
    slug: str
    contact_email: str | None
    status: str
    created_at: datetime
    approved_at: datetime | None
    active_key_count: int


class TranscriptLanguageOption(BaseModel):
    code: str
    name: str


class TranscriptLanguageResponse(BaseModel):
    language: str | None
    options: list[TranscriptLanguageOption]


class TranscriptLanguageUpdate(BaseModel):
    language: str | None

    @field_validator("language")
    @classmethod
    def _known_language(cls, value: str | None) -> str | None:
        if value is not None and value not in LANGUAGES:
            raise ValueError(f"Unsupported transcript language '{value}'.")
        return value
