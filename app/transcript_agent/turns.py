"""Splits a raw transcript into speaker turns.

Mirrors the console's parseTranscript.ts so refined lines match the turns shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.transcript_agent.schemas import Speaker

_AGENT_PREFIXES = frozenset({"assistant", "agent", "bot", "ai"})
_PATIENT_PREFIXES = frozenset({"user", "customer", "patient", "human", "caller"})
_PREFIX_LINE = re.compile(r"^([A-Za-z][A-Za-z ]*):\s*(.*)$")


@dataclass
class Turn:
    speaker: Speaker
    text: str


def _match_speaker(prefix: str) -> Speaker | None:
    key = prefix.lower().strip()
    if key in _AGENT_PREFIXES:
        return "agent"
    if key in _PATIENT_PREFIXES:
        return "patient"
    return None


def split_turns(transcript: str | None) -> list[Turn]:
    turns: list[Turn] = []
    for raw_line in (transcript or "").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        match = _PREFIX_LINE.match(line)
        speaker = _match_speaker(match[1]) if match else None
        if match and speaker:
            turns.append(Turn(speaker=speaker, text=match[2]))
        elif turns:
            turns[-1].text += f"\n{line}"
    return turns
