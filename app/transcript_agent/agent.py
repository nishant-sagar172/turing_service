"""Asks the model for the refined lines and checks they match the turns."""

from __future__ import annotations

import asyncio
import json
from functools import lru_cache

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.transcript_agent.config import TranscriptAgentSettings
from app.transcript_agent.languages import LANGUAGES
from app.transcript_agent.prompts import SYSTEM_PROMPT
from app.transcript_agent.schemas import RefinedLine, RefinedTurns
from app.transcript_agent.turns import Turn


class RefinementError(RuntimeError):
    """The model's answer does not match the turns that were sent."""


@lru_cache
def _chat_model(model_name: str, api_key: str | None, timeout: float) -> BaseChatModel:
    # A single attempt: retries are counted per call by the service.
    model: BaseChatModel = init_chat_model(
        model_name, api_key=api_key, timeout=timeout, max_retries=1
    )
    return model


async def refine_turns(
    turns: list[Turn], language: str, settings: TranscriptAgentSettings
) -> list[RefinedLine]:
    """Return one line per turn. Turns without text are not sent to the model."""
    spoken = {
        number: turn
        for number, turn in enumerate(turns, start=1)
        if turn.text.strip()
    }
    payload = [
        {"number": number, "speaker": turn.speaker, "text": turn.text}
        for number, turn in spoken.items()
    ]
    model = _chat_model(
        settings.transcript_agent_model,
        settings.google_api_key,
        settings.transcript_agent_timeout_seconds,
    )
    async with asyncio.timeout(settings.transcript_agent_timeout_seconds):
        result = await model.with_structured_output(RefinedTurns).ainvoke(
            [
                ("system", SYSTEM_PROMPT.format(language=LANGUAGES[language])),
                ("human", json.dumps(payload, ensure_ascii=False)),
            ]
        )

    if not isinstance(result, RefinedTurns):
        raise RefinementError("no structured answer")
    refined = {turn.number: turn for turn in result.turns}
    if len(refined) != len(result.turns) or refined.keys() != spoken.keys():
        raise RefinementError("turn numbers do not match")
    if any(
        not turn.regional.strip() or not turn.english.strip() for turn in result.turns
    ):
        raise RefinementError("empty line")

    return [
        RefinedLine(
            speaker=turn.speaker,
            original=turn.text,
            regional=refined[number].regional if number in refined else "",
            english=refined[number].english if number in refined else "",
        )
        for number, turn in enumerate(turns, start=1)
    ]
