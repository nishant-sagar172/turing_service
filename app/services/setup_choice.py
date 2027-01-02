"""What a call came to, in the centre's own words: the task type, outcome and reason
chosen from the lists its Kalaam sends (client_settings.master_data), returned by code;
the same for any other care the patient settled on the call, such as a test already done;
and care they asked the hospital to arrange, which Kalaam adds as a task.

The AI chooses them in the same reading that gives call_outcome, which stays what Turing
itself goes by (its dashboard, its retries). A centre that has sent no lists gets no choice
and the instructions are as they were.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.services import client_settings

logger = logging.getLogger("turing.analysis")

_TASK_TYPE, _OUTCOME, _REASON = "setup_task_type", "setup_outcome", "setup_reason"
_OTHERS = "setup_other_tasks"
_ASKED = "setup_asked_for"
_ESCALATED_GROUP = "escalate"


@dataclass(frozen=True)
class SetupLists:
    task_types: list[dict[str, Any]]
    groups: list[dict[str, Any]]
    escalation_types: list[dict[str, Any]]

    @property
    def outcomes(self) -> dict[str, dict[str, Any]]:
        return {o["code"]: o for group in self.groups for o in group["outcomes"]}

    @property
    def other_outcomes(self) -> dict[str, dict[str, Any]]:
        """Those other care can have: an escalation is the whole call's outcome."""
        return {
            o["code"]: o
            for group in self.groups
            if group["code"] != _ESCALATED_GROUP
            for o in group["outcomes"]
        }


async def setup_lists(
    client_id: uuid.UUID, center_id: uuid.UUID | None
) -> SetupLists | None:
    """The centre's lists; None until its outcomes are here."""
    if center_id is None:
        return None
    groups = await client_settings.master_data(client_id, center_id, "outcomes")
    if not groups:
        return None
    return SetupLists(
        await client_settings.master_data(client_id, center_id, "task_types") or [],
        groups,
        await client_settings.master_data(client_id, center_id, "escalation_types")
        or [],
    )


def _line(item: dict[str, Any], description: str = "", indent: str = "") -> str:
    text = f"{indent}- {item['code']}: {item['name']}"
    return f"{text}. {description}" if description else text


def prompt_section(lists: SetupLists) -> str:
    """The lists and how to choose from them, added to the instructions."""
    described = {e["code"]: e.get("description") or "" for e in lists.escalation_types}
    outcomes = []
    for group in lists.groups:
        outcomes.append(f"{group['name']}:")
        for outcome in group["outcomes"]:
            outcomes.append(_line(outcome, described.get(outcome["code"], "")))
            outcomes.extend(_line(r, indent="    ") for r in outcome["reasons"])
    task_types = [
        _line(
            t,
            " ".join(
                filter(
                    None,
                    (
                        t.get("description"),
                        "Never booked." if t.get("allow_booking") is False else "",
                    ),
                )
            ),
        )
        for t in lists.task_types
    ]
    return "\n".join(
        (
            "\n\nTHE HOSPITAL'S OWN LISTS. As well as call_outcome, say what the call "
            "came to in the hospital's own terms. Return codes, exactly as written here.",
            f"\n{_OUTCOME}: the one outcome below that a staff member would record for "
            "this call. It must say the same as call_outcome: an escalation is one of "
            "the escalated outcomes, a fixed booking is the booked one. Choose the most "
            "specific. null when none describes the call, or nothing was settled. When "
            "the patient settled several kinds of care, this is the one the call was "
            "made about.",
            f"{_REASON}: the one reason listed under the outcome you chose, when the "
            "patient gave it or it is clear from the call; else null.",
            f"{_TASK_TYPE}: the one kind of care the outcome is about; null when the "
            "call does not say.",
            f"{_OTHERS}: every OTHER kind of care the patient themselves clearly settled "
            "on this call, each once, with its own outcome, reason and follow_up_date: "
            "already done, not wanted, or agreed for a later day. Usually empty. Leave "
            f"out the care in {_TASK_TYPE}, anything only the agent mentioned, and "
            "anything you are not sure of. Never an escalated outcome. The booked "
            "outcome only when it was booked for the same appointment as the call's "
            "own care. follow_up_date: the day agreed for that care (YYYY-MM-DD), by "
            "the same rules as the call's; else null.",
            f"{_ASKED}: every kind of care the patient themselves asked the hospital to "
            "arrange on this call and that is still to be arranged, each once. Usually "
            f"empty. Leave out the care the call was made about, care in {_OTHERS}, care "
            "only the agent mentioned, a question about care, and anything you are not "
            "sure of. at_home: true only when they want it done at their home.",
            "\nOUTCOMES, EACH WITH ITS REASONS:",
            *outcomes,
            "\nTASK TYPES:",
            *task_types,
        )
    )


def schema_fields(lists: SetupLists) -> dict[str, Any]:
    """The choice's fields, limited to the centre's codes."""
    reasons = {r["code"] for o in lists.outcomes.values() for r in o["reasons"]}
    task_types = [t["code"] for t in lists.task_types]
    fields = {
        _OUTCOME: _one_of(list(lists.outcomes)),
        _REASON: _one_of(sorted(reasons)),
        _TASK_TYPE: _one_of(task_types),
    }
    other = {
        "task_type": _one_of(task_types),
        "outcome": _one_of(list(lists.other_outcomes)),
        "reason": _one_of(sorted(reasons)),
        "follow_up_date": {"type": ["string", "null"]},
    }
    return {
        **fields,
        _OTHERS: {
            "type": "array",
            "description": "Other care the patient settled on the call; usually empty.",
            "items": {
                "type": "object",
                "properties": other,
                "required": list(other),
                "additionalProperties": False,
            },
        },
        _ASKED: {
            "type": "array",
            "description": "Care the patient asked to have arranged; usually empty.",
            "items": {
                "type": "object",
                "properties": {
                    "task_type": _one_of(task_types),
                    "at_home": {"type": "boolean"},
                },
                "required": ["task_type", "at_home"],
                "additionalProperties": False,
            },
        },
    }


def _one_of(codes: list[str]) -> dict[str, Any]:
    if not codes:
        return {"type": "null"}
    return {
        "anyOf": [{"type": "string", "enum": codes}, {"type": "null"}],
        "description": "From the hospital's own lists; null if none fits.",
    }


def chosen(
    result: dict[str, Any], lists: SetupLists, valid_day: Callable[[Any], date | None]
) -> dict[str, Any] | None:
    """The choice, only what the lists have: {task_type, outcome, reason, others, asked},
    without those not chosen; None when nothing was. others: [{task_type, outcome, reason,
    follow_up_date}], the last two when given. asked: [{task_type, at_home}], the last when
    true."""
    outcome = lists.outcomes.get(result.get(_OUTCOME) or "")
    found = {
        "task_type": _listed(result.get(_TASK_TYPE), lists.task_types, _TASK_TYPE),
        "outcome": outcome["code"] if outcome else None,
        "reason": _listed(
            result.get(_REASON), outcome["reasons"] if outcome else [], _REASON
        ),
    }
    kept: dict[str, Any] = {name: code for name, code in found.items() if code}
    if others := _others(result.get(_OTHERS), lists, found["task_type"], valid_day):
        kept["others"] = others
    settled = {other["task_type"] for other in others}
    if asked := _asked(result.get(_ASKED), lists, settled):
        kept["asked"] = asked
    return kept or None


def _others(
    said: Any,
    lists: SetupLists,
    main: str | None,
    valid_day: Callable[[Any], date | None],
) -> list[dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    unclear = {main}
    for item in said if isinstance(said, list) else []:
        if not isinstance(item, dict):
            continue
        task_type = _listed(item.get("task_type"), lists.task_types, _TASK_TYPE)
        outcome = lists.other_outcomes.get(item.get("outcome") or "")
        if task_type is None or outcome is None or task_type in unclear:
            continue
        if task_type in found:  # two outcomes for one kind of care: neither is certain
            unclear.add(task_type)
            del found[task_type]
            continue
        reason = _listed(item.get("reason"), outcome["reasons"], _REASON)
        day = valid_day(item.get("follow_up_date"))
        found[task_type] = {
            "task_type": task_type,
            "outcome": outcome["code"],
            **({"reason": reason} if reason else {}),
            **({"follow_up_date": day.isoformat()} if day else {}),
        }
    return list(found.values())


def _asked(
    said: Any, lists: SetupLists, settled: set[str]
) -> list[dict[str, str | bool]]:
    found: dict[str, dict[str, str | bool]] = {}
    for item in said if isinstance(said, list) else []:
        if not isinstance(item, dict):
            continue
        task_type = _listed(item.get("task_type"), lists.task_types, _TASK_TYPE)
        if task_type is None or task_type in settled:
            continue
        at_home = item.get("at_home") is True or "at_home" in found.get(task_type, {})
        found[task_type] = {
            "task_type": task_type,
            **({"at_home": True} if at_home else {}),
        }
    return list(found.values())


def _listed(code: Any, items: list[dict[str, Any]], field: str) -> str | None:
    if code is None:
        return None
    if any(item["code"] == code for item in items):
        return str(code)
    logger.debug("Dropped LLM %s: not in the centre's list", field)
    return None
