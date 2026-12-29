from __future__ import annotations

from typing import Any

from app.core.variables import (
    resolve_agent_variables,
    validate_variables,
)
from app.core.voice_engine import VoiceEngineClient


async def resolve_variables(
    client: VoiceEngineClient, agent_id: str, overrides: dict[str, Any]
) -> dict[str, list[str]]:
    return resolve_agent_variables(await client.get_agent(agent_id), overrides)


def check(
    provided: set[str], contract: dict[str, list[str]]
) -> tuple[list[str], list[str]]:
    return validate_variables(provided, contract["required"], contract["optional"])
