"""Schemas for call analysis (LLM classification) and enriched call responses."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from app.services.date_resolver import to_ist
from app.services.dispositions import (
    resolve_legacy_disposition,
    resolve_legacy_outcome,
)
from app.transcript_agent.schemas import RefinedLine

if TYPE_CHECKING:
    from app.db.models import CallAnalysis


def _ist_or_none(moment: datetime | None) -> datetime | None:
    return to_ist(moment) if moment else None


class CallAnalysisResult(BaseModel):
    outcome: str | None = None
    call_outcome: str | None = None
    disposition_status: str | None = None
    sub_status: str | None = None
    legacy_disposition_status: str | None = None
    legacy_sub_status: str | None = None
    workflow_code: str | None = None
    summary: str | None
    reason: str | None
    requests: list[str]
    urgency: str | None = None
    confidence: float | None = None
    symptoms_reported: list[str] | None = None
    follow_up_date: date | None = None
    appointment_date: date | None = None
    appointment_time: str | None = None
    not_interested_reason: str | None = None
    do_not_call: bool | None = None
    callback_at: datetime | None = None
    preferred_appointment_at: datetime | None = None
    preferred_doctor: str | None = None
    reschedule_requested: bool | None = None
    reschedule_to: datetime | None = None
    deceased_reported: bool | None = None
    estimate_amount: float | None = None
    setup_choice: dict[str, Any] | None = None
    model_used: str | None
    analyzed_at: datetime | None

    @classmethod
    def from_model(cls, analysis: "CallAnalysis | None") -> "CallAnalysisResult | None":
        if analysis is None:
            return None
        legacy = resolve_legacy_disposition(
            analysis.workflow_code, analysis.call_outcome
        )
        return cls(
            outcome=resolve_legacy_outcome(analysis.call_outcome),
            call_outcome=analysis.call_outcome,
            disposition_status=analysis.disposition_status,
            sub_status=analysis.sub_status,
            legacy_disposition_status=legacy.status if legacy else None,
            legacy_sub_status=legacy.sub_status if legacy else None,
            workflow_code=analysis.workflow_code,
            summary=analysis.summary,
            reason=analysis.reason,
            requests=analysis.requests or [],
            urgency=analysis.urgency,
            confidence=analysis.confidence,
            symptoms_reported=analysis.symptoms_reported or [],
            follow_up_date=analysis.follow_up_date,
            appointment_date=analysis.appointment_date,
            appointment_time=analysis.appointment_time,
            not_interested_reason=analysis.not_interested_reason,
            do_not_call=analysis.do_not_call,
            callback_at=_ist_or_none(analysis.callback_at),
            preferred_appointment_at=_ist_or_none(analysis.preferred_appointment_at),
            preferred_doctor=analysis.preferred_doctor,
            reschedule_requested=analysis.reschedule_requested,
            reschedule_to=_ist_or_none(analysis.reschedule_to),
            deceased_reported=analysis.deceased_reported,
            estimate_amount=analysis.estimate_amount,
            setup_choice=analysis.setup_choice,
            model_used=analysis.model_used,
            analyzed_at=analysis.analyzed_at,
        )


class CallListItem(BaseModel):
    call_id: str | None
    agent_id: str
    batch_id: uuid.UUID | None
    contact_number: str | None
    from_number: str | None
    status: str
    duration: float | None
    cost: float | None
    hangup_reason: str | None
    recording_url: str | None
    created_at: str | None
    analysis: CallAnalysisResult | None


RefinedTranscriptStatus = Literal["off", "pending", "ready", "failed"]


class RefinedTranscript(BaseModel):
    language: str
    language_name: str
    lines: list[RefinedLine]


class CallDetail(CallListItem):
    # Kalaam's; None where the call was made without one.
    customer_id: str
    center_id: uuid.UUID | None
    patient_id: uuid.UUID | None
    transcript: str | None
    extracted_data: dict[str, Any] | None
    patient_ref: str | None
    retry_count: int | None
    refined_transcript: RefinedTranscript | None = None
    refined_transcript_status: RefinedTranscriptStatus = "off"


class CallListResponse(BaseModel):
    items: list[CallListItem]
    total: int
    page: int
    page_size: int
    pages: int
