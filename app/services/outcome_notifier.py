"""Forwards full call outcomes to a client's own callback endpoint.

Payload is signed with HMAC-SHA256 over the raw JSON body:
``X-Webhook-Signature: sha256=<hexdigest>``.

Forwarding is best-effort: failures are logged, never raised, so the inbound
voice-engine webhook is always ACKed (the reconcile poll covers missed
deliveries). The URL/secret are per-client (``clients``), resolved by
the caller from the owning row's ``client_id`` before this is invoked.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime
from typing import Any

import httpx

from app.db.models import Batch, Call, CallAnalysis
from app.services.date_resolver import to_ist
from app.services.dispositions import (
    resolve_legacy_disposition,
    resolve_legacy_outcome,
)

logger = logging.getLogger("turing.notifier")


def _ist_iso(moment: datetime | None) -> str | None:
    return to_ist(moment).isoformat() if moment else None


def build_outcome(
    call: Call,
    voice_batch_id: str | None,
    analysis: CallAnalysis | None = None,
    *,
    customer_id: str,
) -> dict[str, Any]:
    """The full call outcome forwarded to a client's webhook.

    Carries the complete record: call metadata, transcript, extracted data, and
    the entire analysis block (outcome + disposition + every classified field),
    so a client can act on the webhook alone without calling back. ``analysis``
    is None only when classification could not run (e.g. no LLM key configured).
    """
    from_number = call.from_number or (call.batch.from_number if call.batch else None)

    legacy = (
        resolve_legacy_disposition(analysis.workflow_code, analysis.call_outcome)
        if analysis
        else None
    )
    analysis_block = (
        {
            "outcome": resolve_legacy_outcome(analysis.call_outcome),
            "call_outcome": analysis.call_outcome,
            "disposition_status": analysis.disposition_status,
            "sub_status": analysis.sub_status,
            "legacy_disposition_status": legacy.status if legacy else None,
            "legacy_sub_status": legacy.sub_status if legacy else None,
            "workflow_code": analysis.workflow_code,
            "summary": analysis.summary,
            "reason": analysis.reason,
            "requests": analysis.requests or [],
            "urgency": analysis.urgency,
            "confidence": analysis.confidence,
            "symptoms_reported": analysis.symptoms_reported or [],
            "follow_up_date": (
                analysis.follow_up_date.isoformat() if analysis.follow_up_date else None
            ),
            "appointment_date": (
                analysis.appointment_date.isoformat()
                if analysis.appointment_date
                else None
            ),
            "appointment_time": analysis.appointment_time,
            "not_interested_reason": analysis.not_interested_reason,
            "do_not_call": analysis.do_not_call,
            "callback_at": _ist_iso(analysis.callback_at),
            "preferred_appointment_at": _ist_iso(analysis.preferred_appointment_at),
            "preferred_doctor": analysis.preferred_doctor,
            "reschedule_requested": analysis.reschedule_requested,
            "reschedule_to": _ist_iso(analysis.reschedule_to),
            "deceased_reported": analysis.deceased_reported,
            "estimate_amount": analysis.estimate_amount,
            "setup_choice": analysis.setup_choice,
            "model_used": analysis.model_used,
            "analyzed_at": (
                analysis.analyzed_at.isoformat() if analysis.analyzed_at else None
            ),
        }
        if analysis
        else None
    )
    center_id = call.batch.center_id if call.batch else None
    return {
        "customer_id": customer_id,
        "center_id": str(center_id) if center_id else None,
        "patient_id": str(call.patient_id) if call.patient_id else None,
        "turing_call_id": str(call.id),
        "turing_batch_id": voice_batch_id,
        "voice_call_id": call.voice_call_id,
        "patient_uhid": call.patient_ref,
        "client_ref": call.client_ref,
        "contact_number": call.contact_number,
        "from_number": from_number,
        "agent_id": call.agent_id,
        "status": call.status,
        "recording_url": call.recording_url,
        "cost": call.cost,
        "duration": call.duration,
        "hangup_reason": call.hangup_reason,
        "retry_count": call.retry_count,
        "created_at": call.created_at.isoformat() if call.created_at else None,
        "transcript": call.transcript,
        "extracted_data": call.extracted_data,
        "analysis": analysis_block,
    }


def build_batch_event(
    batch: Batch, *, customer_id: str, calls_closed_as: str | None
) -> dict[str, Any]:
    """Batch lifecycle change forwarded to a client's webhook (no call id).

    ``calls_closed_as`` is the final status of its calls that were never started.
    """
    return {
        "event": "batch.status",
        "customer_id": customer_id,
        "center_id": str(batch.center_id) if batch.center_id else None,
        "turing_batch_id": batch.voice_batch_id,
        "status": batch.status,
        "valid_contacts": batch.valid_count,
        "total_contacts": batch.total_count,
        "scheduled_at": batch.scheduled_at,
        "calls_closed_as": calls_closed_as,
    }


def batch_event_url(webhook_url: str) -> str:
    """The client's outcome URL ends in /call-completed; batch events go to /events."""
    base, sep, tail = webhook_url.rstrip("/").rpartition("/")
    return f"{base}/events" if sep and tail == "call-completed" else webhook_url


def sign_body(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


async def forward_outcome(
    outcome: dict[str, Any],
    *,
    webhook_url: str | None,
    webhook_secret: str | None,
    timeout_seconds: float,
) -> bool:
    """POST the lean outcome to the client's configured webhook_url."""
    if not webhook_url:
        logger.debug("No webhook_url configured for this client; forwarding disabled.")
        return False

    body = json.dumps(outcome, default=str).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if webhook_secret:
        headers["X-Webhook-Signature"] = sign_body(body, webhook_secret)

    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(webhook_url, content=body, headers=headers)
        if response.is_error:
            logger.warning(
                "Client callback returned %s for call %s",
                response.status_code,
                outcome.get("turing_call_id"),
            )
            return False
        return True
    except httpx.HTTPError as exc:
        logger.warning(
            "Client callback failed for call %s: %s",
            outcome.get("turing_call_id"),
            exc,
        )
        return False
