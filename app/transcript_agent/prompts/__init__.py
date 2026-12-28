"""Prompts of the transcript agent, kept in YAML beside this module."""

from pathlib import Path

import yaml
from pydantic import BaseModel


class PromptTemplate(BaseModel):
    system_prompt: str
    user_prompt: str


def _load(name: str) -> PromptTemplate:
    path = Path(__file__).with_name(f"{name}.yaml")
    return PromptTemplate.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


REFINE_TRANSCRIPT = _load("refine_transcript")
