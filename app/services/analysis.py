"""LLM-based call outcome classification.

The provider, model, API key and retries are the client's own (``clients``).

Both Anthropic and OpenAI paths enforce structured output via tool/schema
constraints — the model cannot return values outside the allowed enum set.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any


def _is_retryable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status == 429 or status >= 500
    return type(exc).__name__ in {
        "APIConnectionError",
        "APITimeoutError",
        "APIConnectionTimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "TimeoutException",
    }


class AnalysisUnavailable(Exception):
    """The AI provider could not be used; the same call may work later."""


def _is_provider_down(exc: Exception) -> bool:
    # 401/403: a wrong or expired key fails every call until it is replaced.
    return _is_retryable(exc) or getattr(exc, "status_code", None) in {401, 403}


from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Call, CallAnalysis, Client
from app.services import client_settings
from app.services.analysis_prompt import (
    NOT_INTERESTED_REASONS,
    URGENCY_LEVELS,
    build_system_prompt,
    build_tool_schema,
    build_user_content,
    call_datetime_ist,
)
from app.services.date_resolver import COUNTRY_RULES, to_ist
from app.services.dispositions import resolve_disposition
from app.services.setup_choice import (
    chosen,
    prompt_section,
    schema_fields,
    setup_lists,
)
from app.services.workflows import (
    DEFAULT_WORKFLOW_CODE,
    NOT_CONNECTED_OUTCOME,
    WORKFLOWS,
    outcomes_for_workflow,
)

logger = logging.getLogger("turing.analysis")

# Marks an analysis derived from the call status alone, with no transcript.
STATUS_CLASSIFIER_MODEL = "status-classifier/v1"

_FALLBACK_REASON = "other"
_MAX_DOCTOR_LENGTH = 120
_REASON_OUTCOMES = frozenset({"declined", "done_elsewhere"})
_BOOKING_OUTCOME = "scheduled_booking"
_MAX_DAYS_AHEAD = COUNTRY_RULES["IN"].max_days_ahead
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# ── LLM client caching ───────────────────────────────────────────────────────

# Keyed by api_key. An async provider client owns an httpx connection pool that
# must be aclose()d; lru_cache eviction drops the client without closing it,
# leaking the pool. These clients are long-lived and few (one per distinct key),
# so a plain unbounded cache — never evicting, never leaking — is the right fit.
_anthropic_clients: dict[str, Any] = {}
_openai_clients: dict[str, Any] = {}


def _get_anthropic_client(api_key: str) -> Any:
    client = _anthropic_clients.get(api_key)
    if client is None:
        import anthropic

        client = anthropic.AsyncAnthropic(api_key=api_key)
        _anthropic_clients[api_key] = client
    return client


def _get_openai_client(api_key: str) -> Any:
    client = _openai_clients.get(api_key)
    if client is None:
        import openai

        client = openai.AsyncOpenAI(api_key=api_key)
        _openai_clients[api_key] = client
    return client


# ── Provider call helpers ─────────────────────────────────────────────────────


async def _call_anthropic(
    api_key: str,
    model: str,
    system: str,
    user_content: str,
    tool_schema: dict[str, Any],
    max_tokens: int,
) -> dict[str, Any]:
    client = _get_anthropic_client(api_key)
    response = await client.messages.create(
        model=model,
        # Needs room for the full structured output (summary + reason + two
        # arrays): 1024 truncated verbose calls, which then hard-fail as
        # unretryable and never get an analysis row at all.
        max_tokens=max_tokens,
        system=system,
        tools=[tool_schema],
        tool_choice={"type": "tool", "name": "classify_call"},
        messages=[{"role": "user", "content": user_content}],
    )
    # A truncated response leaves the tool_use input partially populated, which
    # would surface as a missing call_outcome and get silently downgraded — so
    # treat truncation as a hard failure rather than classifying on half a JSON.
    if getattr(response, "stop_reason", None) == "max_tokens":
        raise ValueError("Anthropic response truncated at max_tokens")
    for block in response.content:
        if block.type == "tool_use" and block.name == "classify_call":
            return dict(block.input)
    raise ValueError("No classify_call tool_use block in Anthropic response")


async def _call_openai(
    api_key: str,
    model: str,
    system: str,
    user_content: str,
    tool_schema: dict[str, Any],
) -> dict[str, Any]:
    client = _get_openai_client(api_key)
    json_schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "classify_call",
            "strict": True,
            "schema": {
                **tool_schema["input_schema"],
                "additionalProperties": False,
            },
        },
    }
    response = await client.chat.completions.create(
        model=model,
        response_format=json_schema,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
    )
    message = response.choices[0].message
    # A refusal (or any empty completion) carries no content. Parsing it as "{}"
    # would let the caller's default silently record a `follow_up` that is never
    # retried, so fail loudly and leave the call unanalysed instead.
    refusal = getattr(message, "refusal", None)
    if refusal:
        raise ValueError(f"OpenAI refused to classify the call: {refusal}")
    if not message.content:
        raise ValueError("Empty content in OpenAI response")
    parsed = json.loads(message.content)
    if not isinstance(parsed, dict):
        raise ValueError("OpenAI response was not a JSON object")
    return parsed


# ── Date / reason validation ──────────────────────────────────────────────────


def _dropped(field: str, why: str) -> None:
    """Log only the field name and reason — never the value (may hold PHI)."""
    logger.debug("Dropped LLM %s: %s", field, why)


def _valid_date(value: Any, call_date: date, field: str) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        _dropped(field, "not a string")
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        _dropped(field, "not an ISO date")
        return None
    if call_date <= parsed <= call_date + timedelta(days=_MAX_DAYS_AHEAD):
        return parsed
    _dropped(field, "outside the allowed date window")
    return None


def _valid_time(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and _TIME_RE.match(value):
        return value
    _dropped(field, "not HH:MM")
    return None


def _valid_reason(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and value in NOT_INTERESTED_REASONS:
        return value
    _dropped(field, "not an allowed reason, using fallback")
    return _FALLBACK_REASON


def _valid_datetime(value: Any, call_at: datetime, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        _dropped(field, "not a string")
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        _dropped(field, "not an ISO date-time")
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=call_at.tzinfo)
    if call_at <= parsed <= call_at + timedelta(days=_MAX_DAYS_AHEAD):
        return to_ist(parsed)
    _dropped(field, "outside the allowed date window")
    return None


def _valid_doctor(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    return name[:_MAX_DOCTOR_LENGTH] or None


def _valid_amount(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _dropped("estimate_amount", "not a number")
        return None
    if not math.isfinite(value) or value <= 0:
        _dropped("estimate_amount", "not a positive finite number")
        return None
    return float(value)


def _extract_human_fields(
    result: dict[str, Any], call_outcome: str, call_date: date
) -> dict[str, Any]:
    """Validated follow-up / appointment / reason fields; invalid values become None."""
    booked = call_outcome == _BOOKING_OUTCOME
    return {
        "follow_up_date": _valid_date(
            result.get("follow_up_date"), call_date, "follow_up_date"
        ),
        "appointment_date": (
            _valid_date(result.get("appointment_date"), call_date, "appointment_date")
            if booked
            else None
        ),
        "appointment_time": (
            _valid_time(result.get("appointment_time"), "appointment_time")
            if booked
            else None
        ),
        "not_interested_reason": (
            _valid_reason(result.get("not_interested_reason"), "not_interested_reason")
            if call_outcome in _REASON_OUTCOMES
            else None
        ),
        "do_not_call": result.get("do_not_call") is True,
    }


def _extract_loop_fields(
    result: dict[str, Any], call_outcome: str, call_at: datetime
) -> dict[str, Any]:
    """Validated callback / preference / reschedule / deceased / estimate fields."""
    reschedule = result.get("reschedule_requested") is True
    return {
        "callback_at": _valid_datetime(
            result.get("callback_at"), call_at, "callback_at"
        ),
        "preferred_appointment_at": (
            _valid_datetime(
                result.get("preferred_appointment_at"),
                call_at,
                "preferred_appointment_at",
            )
            if call_outcome != _BOOKING_OUTCOME
            else None
        ),
        "preferred_doctor": _valid_doctor(result.get("preferred_doctor")),
        "reschedule_requested": reschedule,
        "reschedule_to": (
            _valid_datetime(result.get("reschedule_to"), call_at, "reschedule_to")
            if reschedule
            else None
        ),
        "deceased_reported": result.get("deceased_reported") is True,
        "estimate_amount": _valid_amount(result.get("estimate_amount")),
    }


# ── Core analysis ─────────────────────────────────────────────────────────────


def workflow_code_for(
    call: Call, batch_workflow_code: str | None, client: Client
) -> str:
    """Calling workflow: the call's own (single calls), its batch, then the
    client default."""
    for code in (
        call.workflow_code,
        batch_workflow_code,
        client.default_workflow_code,
    ):
        if code in WORKFLOWS:
            return str(code)
    return DEFAULT_WORKFLOW_CODE


async def classify_transcript(
    call: Call,
    workflow_code: str,
    client: Client,
) -> dict[str, Any] | None:
    """The analysis columns for a call's transcript, or None if it can't be read.

    Uses no database connection. Raises AnalysisUnavailable when the provider is
    down, so the caller can try the same call again later.
    """
    if not call.transcript:
        logger.debug("Skipping analysis for call %s — no transcript", call.id)
        return None

    provider, model = (
        client.analysis_llm_provider,
        client.analysis_llm_model,
    )
    if not provider or not model:
        logger.error("Client %s has no AI provider or model set", call.client_id)
        raise AnalysisUnavailable("no provider or model")
    max_attempts = client.analysis_max_attempts
    try:
        api_key = client_settings.required_secret(client, "analysis_llm_api_key")
    except client_settings.SettingMissingError as exc:
        logger.error("Call %s not analysed: %s", call.id, exc)
        raise AnalysisUnavailable(str(exc)) from exc

    system = build_system_prompt(workflow_code)
    tool_schema = build_tool_schema(workflow_code)
    user_content = build_user_content(call)
    lists = await setup_lists(
        call.client_id, call.batch.center_id if call.batch else None
    )
    if lists:
        system += prompt_section(lists)
        fields = tool_schema["input_schema"]
        choice = schema_fields(lists)
        fields["properties"].update(choice)
        fields["required"] = [*fields["required"], *choice]

    valid_outcomes = outcomes_for_workflow(workflow_code)

    result: dict[str, Any] | None = None
    for attempt in range(max_attempts):
        try:
            if provider == "anthropic":
                result = await _call_anthropic(
                    api_key,
                    model,
                    system,
                    user_content,
                    tool_schema,
                    client.analysis_max_tokens,
                )
            else:
                result = await _call_openai(
                    api_key, model, system, user_content, tool_schema
                )
            break
        except Exception as exc:
            is_last = attempt + 1 >= max_attempts
            if not _is_retryable(exc) or is_last:
                logger.exception(
                    "LLM analysis failed for call %s (attempt %d/%d, retryable=%s)",
                    call.id,
                    attempt + 1,
                    max_attempts,
                    _is_retryable(exc),
                )
                if _is_provider_down(exc):
                    raise AnalysisUnavailable(type(exc).__name__) from exc
                return None
            logger.warning(
                "LLM analysis attempt %d/%d for call %s failed (%s); retrying",
                attempt + 1,
                max_attempts,
                call.id,
                type(exc).__name__,
            )
            await asyncio.sleep(client.analysis_retry_delay_seconds * (2**attempt))

    if result is None:
        return None

    # Both providers run strict schemas, but on this healthcare classifier an
    # unrecognised value must still fail SAFE, not silently become follow_up: downgrading a mislabelled
    # escalation to a routine follow-up buries a patient-safety event. Record
    # escalation instead — it is valid in every workflow and maps to the
    # "Escalation" disposition, so a human always reviews it.
    call_outcome = result.get("call_outcome")
    if call_outcome not in valid_outcomes:
        logger.error(
            "Call %s: model returned unusable call_outcome %r for workflow_code %r "
            "(provider=%s) — recording escalation for human review. Valid outcomes: %s",
            call.id,
            call_outcome,
            workflow_code,
            provider,
            sorted(valid_outcomes),
        )
        call_outcome = "escalation"

    urgency = result.get("urgency")
    confidence = result.get("confidence")
    call_at = call_datetime_ist(call)
    return {
        **_outcome_fields(workflow_code, call_outcome),
        "summary": result.get("summary") or "",
        "reason": result.get("reason") or "",
        "requests": result.get("requests") or [],
        "urgency": urgency if urgency in URGENCY_LEVELS else None,
        "confidence": (
            float(confidence) if isinstance(confidence, (int, float)) else None
        ),
        "symptoms_reported": result.get("symptoms_reported") or [],
        **_extract_human_fields(result, call_outcome, call_at.date()),
        **_extract_loop_fields(result, call_outcome, call_at),
        "setup_choice": (
            chosen(
                result,
                lists,
                lambda day: _valid_date(day, call_at.date(), "follow_up_date"),
            )
            if lists
            else None
        ),
        "model_used": f"{provider}/{model}",
    }


def classify_status(call: Call, workflow_code: str) -> dict[str, Any]:
    """The analysis columns for a call that has no transcript to read."""
    call_outcome = "no_output" if call.status == "completed" else NOT_CONNECTED_OUTCOME
    return {
        **_outcome_fields(workflow_code, call_outcome),
        "summary": f"Call ended with status: {call.status}",
        "reason": f"Auto-classified from terminal status '{call.status}' "
        "(no transcript).",
        "requests": [],
        "do_not_call": False,
        "reschedule_requested": False,
        "deceased_reported": False,
        "model_used": STATUS_CLASSIFIER_MODEL,
    }


def _outcome_fields(workflow_code: str, call_outcome: str) -> dict[str, Any]:
    disposition = resolve_disposition(workflow_code, call_outcome)
    return {
        "call_outcome": call_outcome,
        "disposition_status": disposition.status,
        "sub_status": disposition.sub_status,
        "workflow_code": workflow_code,
    }


async def save_analysis(
    session: AsyncSession,
    call: Call,
    existing: CallAnalysis | None,
    fields: dict[str, Any],
) -> CallAnalysis:
    analysis = existing or CallAnalysis(
        call_id=call.id,
        client_id=call.client_id,
    )
    for name, value in fields.items():
        setattr(analysis, name, value)
    analysis.analyzed_at = datetime.now(timezone.utc)
    session.add(analysis)
    await session.flush()
    logger.info(
        "Call %s analysed: call_outcome=%s disposition=%s/%s model=%s",
        call.id,
        analysis.call_outcome,
        analysis.disposition_status,
        analysis.sub_status,
        analysis.model_used,
    )
    return analysis


async def analyze_call(
    session: AsyncSession,
    call: Call,
    client: Client,
) -> CallAnalysis | None:
    """Classify a call on request and save the result; None if it failed."""
    workflow_code = workflow_code_for(
        call, call.batch.workflow_code if call.batch else None, client
    )
    try:
        fields = await classify_transcript(call, workflow_code, client)
    except AnalysisUnavailable:
        return None
    if fields is None:
        return None
    existing = (
        await session.execute(
            select(CallAnalysis).where(CallAnalysis.call_id == call.id)
        )
    ).scalar_one_or_none()
    return await save_analysis(session, call, existing, fields)
