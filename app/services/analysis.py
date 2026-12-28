"""LLM-based call outcome classification.

The provider and model are the client's own (``client_config``), as are its retries.
Its API key is its own if it has one, else the server's.

Both Anthropic and OpenAI paths enforce structured output via tool/schema
constraints — the model cannot return values outside the allowed enum set.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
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

from app.config import Settings
from app.core.encryption import EncryptionError, decrypt
from app.db.models import Batch, Call, CallAnalysis, ClientConfig
from app.services.analysis_prompt import (
    URGENCY_LEVELS,
    build_system_prompt,
    build_tool_schema,
    build_user_content,
)
from app.services.dispositions import resolve_disposition
from app.services.workflows import (
    DEFAULT_WORKFLOW_CODE,
    NOT_CONNECTED_OUTCOME,
    WORKFLOWS,
    outcomes_for_workflow,
)

logger = logging.getLogger("turing.analysis")

# Marks an analysis derived from the call status alone, with no transcript.
STATUS_CLASSIFIER_MODEL = "status-classifier/v1"

# ── API key ───────────────────────────────────────────────────────────────────


def _resolve_api_key(settings: Settings, config: ClientConfig) -> str | None:
    if config.analysis_llm_api_key_enc and settings.encryption_key:
        try:
            return decrypt(config.analysis_llm_api_key_enc, settings.encryption_key)
        except EncryptionError:
            logger.warning(
                "Failed to decrypt per-client LLM API key; falling back to system key"
            )
    return (
        settings.anthropic_api_key
        if config.analysis_llm_provider == "anthropic"
        else settings.openai_api_key
    )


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
) -> dict[str, Any]:
    client = _get_anthropic_client(api_key)
    response = await client.messages.create(
        model=model,
        # Headroom for the full structured output (summary + reason + two
        # arrays): 1024 truncated verbose calls, which then hard-fail as
        # unretryable and never get an analysis row at all.
        max_tokens=2048,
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


# ── Core analysis ─────────────────────────────────────────────────────────────


def workflow_code_for(
    call: Call, batch_workflow_code: str | None, client_config: ClientConfig
) -> str:
    """Calling workflow: the call's own (single calls), its batch, then the
    client default."""
    for code in (
        call.workflow_code,
        batch_workflow_code,
        client_config.default_workflow_code,
    ):
        if code in WORKFLOWS:
            return str(code)
    return DEFAULT_WORKFLOW_CODE


async def _resolve_workflow_code(
    session: AsyncSession,
    call: Call,
    client_config: ClientConfig,
) -> str:
    batch_workflow_code = None
    if call.workflow_code not in WORKFLOWS and call.batch_id is not None:
        batch_workflow_code = (
            await session.execute(
                select(Batch.workflow_code).where(Batch.id == call.batch_id)
            )
        ).scalar_one_or_none()
    return workflow_code_for(call, batch_workflow_code, client_config)


async def classify_transcript(
    call: Call,
    workflow_code: str,
    settings: Settings,
    client_config: ClientConfig,
) -> dict[str, Any] | None:
    """The analysis columns for a call's transcript, or None if it can't be read.

    Uses no database connection. Raises AnalysisUnavailable when the provider is
    down, so the caller can try the same call again later.
    """
    if not call.transcript:
        logger.debug("Skipping analysis for call %s — no transcript", call.id)
        return None

    provider, model = (
        client_config.analysis_llm_provider,
        client_config.analysis_llm_model,
    )
    if not provider or not model:
        logger.error("Client %s has no AI provider or model set", call.client_id)
        raise AnalysisUnavailable("no provider or model")
    max_attempts = client_config.analysis_max_attempts
    api_key = _resolve_api_key(settings, client_config)
    if not api_key:
        logger.warning(
            "No LLM API key available (provider=%s) for call %s — skipping analysis",
            provider,
            call.id,
        )
        return None

    system = build_system_prompt(workflow_code)
    tool_schema = build_tool_schema(workflow_code)
    user_content = build_user_content(call)

    valid_outcomes = outcomes_for_workflow(workflow_code)

    result: dict[str, Any] | None = None
    for attempt in range(max_attempts):
        try:
            if provider == "anthropic":
                result = await _call_anthropic(
                    api_key, model, system, user_content, tool_schema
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
            await asyncio.sleep(
                client_config.analysis_retry_delay_seconds * (2**attempt)
            )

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
        agent_id=call.agent_id,
        batch_id=call.batch_id,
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
    settings: Settings,
    client_config: ClientConfig,
) -> CallAnalysis | None:
    """Classify a call on request and save the result; None if it failed."""
    workflow_code = await _resolve_workflow_code(session, call, client_config)
    try:
        fields = await classify_transcript(call, workflow_code, settings, client_config)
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
