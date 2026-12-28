"""FastAPI dependencies — shared resources injected into route handlers.

Tenant/admin authentication itself happens in ``AuthMiddleware``
(app/middleware.py); these dependencies only *read* what the middleware
already established, so handlers get a typed tenant without re-deriving it.
"""

import uuid
from typing import cast

from fastapi import HTTPException, Request

from app.auth import TenantContext
from app.core.voice_engine import VoiceEngineClient
from app.schemas.ids import parse_id


def get_voice_engine(request: Request) -> VoiceEngineClient:
    """Return the process-wide voice-engine client created during app startup."""
    return cast(VoiceEngineClient, request.app.state.voice_engine)


def get_current_tenant(request: Request) -> TenantContext:
    """Return the authenticated tenant attached by AuthMiddleware.

    Only reachable on routes AuthMiddleware has already gated, so ``tenant``
    is always present; the guard below is defense-in-depth, not the real gate.
    """
    tenant = getattr(request.state, "tenant", None)
    if tenant is None:
        raise HTTPException(
            status_code=401,
            detail={
                "error": "unauthorized",
                "message": "Missing or invalid X-API-Key.",
            },
        )
    return cast(TenantContext, tenant)


def get_center_id(request: Request) -> uuid.UUID:
    """Return the centre AuthMiddleware read from X-Center-Id."""
    return cast(uuid.UUID, request.state.center_id)


def require_patient_id(request: Request) -> None:
    """A request about one call names its patient, or "none" for a call linked to nobody."""
    patient_id = request.headers.get("X-Patient-Id", "").strip().lower()
    if patient_id != "none" and parse_id(patient_id) is None:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "missing_patient_id",
                "message": "Missing or invalid X-Patient-Id.",
            },
        )
