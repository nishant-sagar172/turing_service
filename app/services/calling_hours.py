"""Keeps each client's calling hours on its agents at the voice engine.

The engine checks every call against its agent's hours, retries and long campaigns
included, and moves one outside them to the next allowed time. The hours an agent has
there are noted in ``agent_catalog``, so it is only written to when they differ.
"""

from __future__ import annotations

import logging
from typing import Any, NamedTuple

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.voice_engine import VoiceEngineClient, VoiceEngineError
from app.db.models import AgentCatalog, ClientAgentConfig, ClientConfig
from app.services.client_settings import SettingMissingError
from app.services.voice_engines import VoiceEngines, agent_clients

logger = logging.getLogger("turing.calling_hours")


class Hours(NamedTuple):
    start: int
    end: int


# An agent several clients use may call only when all of them allow it.
_ALLOWED = (
    select(
        ClientAgentConfig.voice_agent_id,
        func.max(ClientConfig.call_start_hour).label("start"),
        func.min(ClientConfig.call_end_hour).label("end"),
    )
    .join(ClientConfig, ClientConfig.client_id == ClientAgentConfig.client_id)
    .where(ClientAgentConfig.enabled.is_(True))
    .group_by(ClientAgentConfig.voice_agent_id)
    .subquery()
)
_WRONG_HOURS = (
    select(AgentCatalog, _ALLOWED.c.start, _ALLOWED.c.end)
    .join(_ALLOWED, _ALLOWED.c.voice_agent_id == AgentCatalog.voice_agent_id)
    .where(
        AgentCatalog.is_present.is_(True),
        or_(
            AgentCatalog.call_start_hour.is_distinct_from(_ALLOWED.c.start),
            AgentCatalog.call_end_hour.is_distinct_from(_ALLOWED.c.end),
        ),
    )
)


def note_engine_hours(agent: AgentCatalog, snapshot: dict[str, Any]) -> None:
    """Note the hours an agent has on the engine, when its answer says."""
    config = snapshot.get("agent_config")
    for holder in (snapshot, config if isinstance(config, dict) else {}):
        if "calling_guardrails" in holder:
            hours = holder["calling_guardrails"] or {}
            agent.call_start_hour = hours.get("call_start_hour")
            agent.call_end_hour = hours.get("call_end_hour")
            return


async def _set(agent: AgentCatalog, engine: VoiceEngineClient, hours: Hours) -> None:
    await engine.set_calling_hours(agent.voice_agent_id, hours.start, hours.end)
    agent.call_start_hour, agent.call_end_hour = hours


async def ensure(
    session: AsyncSession, engine: VoiceEngineClient, voice_agent_id: str
) -> None:
    """Before an agent is told to call: no call is placed if its hours cannot be set."""
    row = (
        await session.execute(
            _WRONG_HOURS.where(AgentCatalog.voice_agent_id == voice_agent_id)
        )
    ).one_or_none()
    if row is None:
        return
    agent, start, end = row
    if start >= end:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "no_common_calling_hours",
                "message": f"The clients using agent '{voice_agent_id}' have no "
                "calling hours in common.",
            },
        )
    await _set(agent, engine, Hours(start, end))


async def ensure_all(session: AsyncSession, voice_engines: VoiceEngines) -> None:
    """Bring every agent in use to its hours, for campaigns already scheduled."""
    wrong = (await session.execute(_WRONG_HOURS)).all()
    if not wrong:
        return
    clients = await agent_clients(
        session, [agent.voice_agent_id for agent, *_ in wrong]
    )
    for agent, start, end in wrong:
        if start >= end:
            logger.error("No common calling hours for agent %s", agent.voice_agent_id)
            continue
        try:
            engine = await voice_engines.for_client(clients[agent.voice_agent_id])
            await _set(agent, engine, Hours(start, end))
        except (VoiceEngineError, SettingMissingError) as exc:
            logger.error(
                "Calling hours of agent %s not set: %s", agent.voice_agent_id, exc
            )
