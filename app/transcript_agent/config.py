"""Transcript agent configuration."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class TranscriptAgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    google_api_key: str | None = Field(default=None)
    transcript_agent_model: str = Field(default="google_genai:gemini-3.5-flash-lite")
    transcript_agent_timeout_seconds: float = Field(default=60.0, gt=0)
    transcript_agent_thinking_level: Literal["minimal", "low", "medium", "high"] = (
        Field(default="low")
    )


@lru_cache
def get_transcript_agent_settings() -> TranscriptAgentSettings:
    return TranscriptAgentSettings()
