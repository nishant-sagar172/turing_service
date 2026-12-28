"""Refines finished calls' transcripts, paying for each call at most once.

``calls.refined_transcript`` holds ``{language, attempts, model, refined_at,
lines}``. An attempt is claimed with a conditional UPDATE on ``attempts`` before
the model is called, and ``refined_at`` marks it as running. A failed attempt
clears ``refined_at``; one lost to a crash keeps it until the claim expires.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.call_status import CONNECTED_STATUSES
from app.db.models import Call, ClientConfig
from app.db.session import get_session_factory
from app.schemas.analysis import RefinedTranscript, RefinedTranscriptStatus
from app.services.tenants import (
    TRANSCRIPT_LANGUAGE_KEY,
    get_config,
    get_transcript_language,
)
from app.transcript_agent.agent import refine_turns
from app.transcript_agent.config import (
    TranscriptAgentSettings,
    get_transcript_agent_settings,
)
from app.transcript_agent.languages import LANGUAGES
from app.transcript_agent.turns import Turn, split_turns

logger = logging.getLogger("turing.refined_transcript")

MAX_ATTEMPTS = 3
_RECOVERY_WINDOW = timedelta(hours=24)
_MAX_CALLS_PER_PASS = 50
_CLAIM_GRACE = timedelta(seconds=60)
_MAX_CONCURRENT = 3

_semaphore = asyncio.Semaphore(_MAX_CONCURRENT)
_tasks: set[asyncio.Task[None]] = set()


@dataclass
class _Claim:
    turns: list[Turn]
    language: str
    attempts: int


def _attempts_column() -> ColumnElement[int]:
    return func.coalesce(Call.refined_transcript["attempts"].as_integer(), 0)


def _spoken_turns(transcript: str | None) -> list[Turn]:
    turns = split_turns(transcript)
    return turns if any(turn.text.strip() for turn in turns) else []


def _stored_value(
    claim: _Claim,
    settings: TranscriptAgentSettings,
    *,
    refined_at: datetime | None,
    lines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "language": claim.language,
        "attempts": claim.attempts,
        "model": settings.transcript_agent_model,
        "refined_at": refined_at.isoformat() if refined_at else None,
        "lines": lines,
    }


def _is_running(stored: dict[str, Any], settings: TranscriptAgentSettings) -> bool:
    started_at = stored.get("refined_at")
    if stored.get("lines") or not started_at:
        return False
    lease = timedelta(seconds=settings.transcript_agent_timeout_seconds) + _CLAIM_GRACE
    return datetime.now(timezone.utc) - datetime.fromisoformat(started_at) < lease


async def _claim_attempt(
    call_id: uuid.UUID, settings: TranscriptAgentSettings
) -> _Claim | None:
    async with get_session_factory()() as session:
        call = await session.get(Call, call_id)
        if call is None or call.status not in CONNECTED_STATUSES:
            return None
        stored = call.refined_transcript or {}
        attempts = stored.get("attempts", 0)
        if (
            stored.get("lines")
            or attempts >= MAX_ATTEMPTS
            or _is_running(stored, settings)
        ):
            return None
        turns = _spoken_turns(call.transcript)
        if not turns:
            return None
        language = get_transcript_language(await get_config(session, call.client_id))
        if language is None:
            return None
        if not settings.google_api_key:
            logger.warning(
                "GOOGLE_API_KEY is not set; transcript of call %s not refined", call_id
            )
            return None

        claim = _Claim(turns=turns, language=language, attempts=attempts + 1)
        claimed = (
            await session.execute(
                update(Call)
                .where(Call.id == call_id, _attempts_column() == attempts)
                .values(
                    refined_transcript=_stored_value(
                        claim, settings, refined_at=datetime.now(timezone.utc)
                    )
                )
                .returning(Call.id)
            )
        ).scalar_one_or_none()
        await session.commit()
    return claim if claimed is not None else None


async def _save_attempt(
    call_id: uuid.UUID, claim: _Claim, value: dict[str, Any]
) -> None:
    async with get_session_factory()() as session:
        await session.execute(
            update(Call)
            .where(Call.id == call_id, _attempts_column() == claim.attempts)
            .values(refined_transcript=value)
        )
        await session.commit()


async def _refine(call_id: uuid.UUID) -> None:
    settings = get_transcript_agent_settings()
    claim = await _claim_attempt(call_id, settings)
    if claim is None:
        return
    try:
        lines = await refine_turns(claim.turns, claim.language, settings)
    except Exception:
        await _save_attempt(
            call_id, claim, _stored_value(claim, settings, refined_at=None)
        )
        raise
    await _save_attempt(
        call_id,
        claim,
        _stored_value(
            claim,
            settings,
            refined_at=datetime.now(timezone.utc),
            lines=[line.model_dump() for line in lines],
        ),
    )


async def refine_call(call_id: uuid.UUID) -> None:
    """Refine one call's transcript if it still needs it. Never raises."""
    try:
        async with _semaphore:
            await _refine(call_id)
    except Exception as exc:
        # The message may quote the transcript, so only the type is logged.
        logger.warning(
            "Transcript refinement failed for call %s: %s", call_id, type(exc).__name__
        )


def schedule_refinement(call_id: uuid.UUID) -> None:
    """Run ``refine_call`` in the background so no caller waits on the model."""
    task = asyncio.create_task(refine_call(call_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def recover_refined_transcripts(session: AsyncSession) -> int:
    """Schedule recent connected calls that are still waiting for refined lines."""
    cutoff = datetime.now(timezone.utc) - _RECOVERY_WINDOW
    call_ids = (
        (
            await session.execute(
                select(Call.id)
                .join(ClientConfig, ClientConfig.client_id == Call.client_id)
                .where(
                    ClientConfig.settings[TRANSCRIPT_LANGUAGE_KEY].astext.in_(
                        list(LANGUAGES)
                    ),
                    Call.status.in_(CONNECTED_STATUSES),
                    Call.transcript != "",
                    Call.created_at >= cutoff,
                    Call.refined_transcript["lines"].astext.is_(None),
                    _attempts_column() < MAX_ATTEMPTS,
                )
                .order_by(Call.created_at)
                .limit(_MAX_CALLS_PER_PASS)
            )
        )
        .scalars()
        .all()
    )
    for call_id in call_ids:
        schedule_refinement(call_id)
    return len(call_ids)


def describe_refinement(
    call: Call, config: ClientConfig | None
) -> tuple[RefinedTranscript | None, RefinedTranscriptStatus]:
    """The refined transcript and its status, as reported by the call detail APIs."""
    stored = call.refined_transcript or {}
    if stored.get("lines"):
        language = stored["language"]
        refined = RefinedTranscript(
            language=language,
            language_name=LANGUAGES.get(language, language),
            lines=stored["lines"],
        )
        return refined, "ready"
    if stored.get("attempts", 0) >= MAX_ATTEMPTS and not _is_running(
        stored, get_transcript_agent_settings()
    ):
        return None, "failed"
    pending = (
        get_transcript_language(config) is not None
        and call.status in CONNECTED_STATUSES
        and bool(_spoken_turns(call.transcript))
        and call.created_at >= datetime.now(timezone.utc) - _RECOVERY_WINDOW
    )
    return None, "pending" if pending else "off"
