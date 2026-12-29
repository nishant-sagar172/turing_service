"""The calling client's own record (/v1/me)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import TenantContext
from app.db.session import get_session
from app.dependencies import get_current_tenant
from app.schemas.me import (
    MeResponse,
    TranscriptLanguageOption,
    TranscriptLanguageResponse,
    TranscriptLanguageUpdate,
)
from app.services import client_settings, tenants
from app.transcript_agent.languages import LANGUAGES

router = APIRouter(prefix="/me", tags=["me"])


@router.get("", response_model=MeResponse)
async def get_me(
    tenant: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_session),
) -> MeResponse:
    found = await tenants.get_client_and_key_count(session, tenant.client_id)
    if found is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "message": "Client not found."},
        )

    client, active_count = found
    return MeResponse(
        client_id=client.id,
        name=client.name,
        slug=client.slug,
        contact_email=client.contact_email,
        status=client.status,
        created_at=client.created_at,
        approved_at=client.approved_at,
        active_key_count=active_count,
    )


def _transcript_language_response(language: str | None) -> TranscriptLanguageResponse:
    return TranscriptLanguageResponse(
        language=language,
        options=[
            TranscriptLanguageOption(code=code, name=name)
            for code, name in LANGUAGES.items()
        ],
    )


@router.get("/transcript-language", response_model=TranscriptLanguageResponse)
async def get_my_transcript_language(
    tenant: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_session),
) -> TranscriptLanguageResponse:
    config = await tenants.get_config(session, tenant.client_id)
    return _transcript_language_response(tenants.get_transcript_language(config))


@router.put("/transcript-language", response_model=TranscriptLanguageResponse)
async def set_my_transcript_language(
    body: TranscriptLanguageUpdate,
    tenant: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_session),
) -> TranscriptLanguageResponse:
    await tenants.set_transcript_language(session, tenant.client_id, body.language)
    await session.commit()
    await client_settings.refresh()
    return _transcript_language_response(body.language)
