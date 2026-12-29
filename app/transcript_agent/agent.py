"""Asks the model for the refined lines and checks they match the turns."""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from functools import lru_cache

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.transcript_agent.config import TranscriptAgentSettings
from app.transcript_agent.languages import LANGUAGES, SCRIPTS
from app.transcript_agent.prompts import REFINE_TRANSCRIPT
from app.transcript_agent.schemas import RefinedLine, RefinedTurns
from app.transcript_agent.turns import Turn


class RefinementError(RuntimeError):
    """The model's answer does not match the turns that were sent."""


_LATIN_SCRIPT = "LATIN"
# Letters used inside medical terms, as in "50 µg", "β-blocker" and "101ºF".
_MEDICAL_SCRIPTS = (
    "GREEK",
    "MICRO SIGN",
    "MASCULINE ORDINAL",
    "FEMININE ORDINAL",
)
# East Asian widths of CJK and ideographic punctuation such as "。".
_CJK_WIDTHS = frozenset({"W", "F", "H"})

# Devanagari to Malayalam, 128 code points each.
_INDIC_BLOCKS = range(0x0900, 0x0D80)
_INDIC_BLOCK_MASK = 0x7F
_SHARED_DANDAS = "\u0964\u0965"
_MAX_STRAY_SHARE = 0.1

_ENGLISH_MARKERS = frozenset(
    "a am and are can for from good have hello i in is it madam morning my no not "
    "of ok okay on please sir thank thanks that the this to we what will yes you "
    "your".split()
)
_MIN_WORDS_TO_JUDGE = 20
_MIN_MARKER_SHARE = 0.2


@lru_cache
def _chat_model(
    model_name: str, api_key: str | None, timeout: float, thinking_level: str
) -> BaseChatModel:
    # A single attempt: retries are counted per call by the service.
    model: BaseChatModel = init_chat_model(
        model_name,
        api_key=api_key,
        timeout=timeout,
        max_retries=1,
        thinking_level=thinking_level,
    )
    return model


def _without_stray_letters(text: str, script: str) -> str:
    """Swap stray letters of another Indian script for the same letter in ``script``.

    The model sometimes slips a look-alike letter from the original into a word.
    Unicode keeps the same letter at the same place in every Indian script block.
    Text with more than a few such letters is in the wrong language: left as is.
    """
    block = ord(unicodedata.lookup(f"{script} LETTER KA")) & ~_INDIC_BLOCK_MASK
    indic = [c for c in text if ord(c) in _INDIC_BLOCKS and c not in _SHARED_DANDAS]
    stray = {c for c in indic if ord(c) & ~_INDIC_BLOCK_MASK != block}
    if sum(c in stray for c in indic) > len(indic) * _MAX_STRAY_SHARE:
        return text
    swaps = {c: chr(block | (ord(c) & _INDIC_BLOCK_MASK)) for c in stray}
    return "".join(
        swaps[c] if c in swaps and swaps[c].isprintable() else c for c in text
    )


def _is_written_in(text: str, scripts: tuple[str, ...]) -> bool:
    """Whether every letter is in one of the scripts and no punctuation is CJK."""
    for char in text:
        if char.isalpha():
            if not unicodedata.name(char, "").startswith(scripts + _MEDICAL_SCRIPTS):
                return False
        elif (
            unicodedata.category(char).startswith("P")
            and unicodedata.east_asian_width(char) in _CJK_WIDTHS
        ):
            return False
    return True


def _reads_as_english(text: str) -> bool:
    """False for another language spelled in Latin letters; short text passes."""
    words = re.findall(r"[a-z]+", text.lower())
    if len(words) < _MIN_WORDS_TO_JUDGE:
        return True
    markers = sum(word in _ENGLISH_MARKERS for word in words)
    return markers / len(words) >= _MIN_MARKER_SHARE


async def refine_turns(
    turns: list[Turn],
    language: str,
    api_key: str,
    settings: TranscriptAgentSettings,
) -> list[RefinedLine]:
    """Return one line per turn. Turns without text are not sent to the model."""
    spoken = {
        number: turn for number, turn in enumerate(turns, start=1) if turn.text.strip()
    }
    payload = [
        {"number": number, "speaker": turn.speaker, "text": turn.text}
        for number, turn in spoken.items()
    ]
    model = _chat_model(
        settings.transcript_agent_model,
        api_key,
        settings.transcript_agent_timeout_seconds,
        settings.transcript_agent_thinking_level,
    )
    language_name = LANGUAGES[language]
    system_prompt = REFINE_TRANSCRIPT.system_prompt.format(language=language_name)
    user_prompt = REFINE_TRANSCRIPT.user_prompt.format(
        language=language_name, turns=json.dumps(payload, ensure_ascii=False)
    )
    async with asyncio.timeout(settings.transcript_agent_timeout_seconds):
        result = await model.with_structured_output(RefinedTurns).ainvoke(
            [("system", system_prompt), ("human", user_prompt)]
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
    for turn in result.turns:
        turn.regional = _without_stray_letters(turn.regional, SCRIPTS[language])
    regional_scripts = (SCRIPTS[language],)
    if not all(
        _is_written_in(turn.regional, regional_scripts)
        and _is_written_in(turn.english, (_LATIN_SCRIPT,))
        for turn in result.turns
    ):
        raise RefinementError("wrong script")
    if not _reads_as_english(" ".join(turn.english for turn in result.turns)):
        raise RefinementError("english is not English")

    return [
        RefinedLine(
            speaker=turn.speaker,
            original=turn.text,
            regional=refined[number].regional if number in refined else "",
            english=refined[number].english if number in refined else "",
        )
        for number, turn in enumerate(turns, start=1)
    ]
