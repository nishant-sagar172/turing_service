"""Operator admin surface (/v1/admin/*).

All routes are gated by X-Admin-Key (checked in AuthMiddleware — this router
adds no auth dependency of its own; the middleware denies before the handler
runs).

Key design choices:
- approve commits before it answers, so a key is never shown unless it was saved.
- Double-approve is rejected with 409 to prevent duplicate key issuance.
- update_config uses exclude_unset so an omitted field is unchanged; an
  explicit null clears the column.
"""

from __future__ import annotations

import logging
import math
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.encryption import EncryptionError, encrypt
from app.core.voice_engine import VoiceEngineError
from app.db.models import (
    Batch,
    Call,
    CallAnalysis,
    Client,
    ClientApiKey,
    ClientConfig,
)
from app.db.session import get_session
from app.dependencies import get_voice_engines
from app.schemas.admin import (
    AgentConfigUpdate,
    ApproveResponse,
    BatchSummaryAdmin,
    CatalogAgentSummary,
    ClientAgentSummary,
    ClientConfigResponse,
    ClientConfigUpdate,
    ClientPhoneNumberSummary,
    ClientSummary,
    CreateClientRequest,
    IssueKeyRequest,
    IssueKeyResponse,
    KeySummary,
    PhoneNumberCatalogSummary,
    PhoneNumberSyncResponse,
    SetAgentsRequest,
    SetPhoneNumbersRequest,
    SyncResponse,
    UpdateClientRequest,
)
from app.schemas.agents import AgentVariables
from app.schemas.analysis import (
    CallAnalysisResult,
    CallDetail,
    CallListItem,
    CallListResponse,
)
from app.schemas.analytics import (
    AgentStats,
    AnalyticsOverview,
    BatchStats,
    TimeseriesPoint,
)
from app.schemas.calls import MakeCallRequest, MakeCallResponse
from app.schemas.common import VoiceEngineStatusResponse
from app.services import (
    agent_sync,
    analytics as analytics_svc,
    client_settings,
    phone_number_sync,
    tenants,
)
from app.services.analysis import analyze_call as _analyze_call
from app.services.call_placement import place_call
from app.services.refined_transcript import describe_refinement
from app.services.store import CALL_LIST_OPTIONS, get_call_by_voice_id
from app.services.variables import resolve_variables
from app.services.voice_engines import VoiceEngines

log = logging.getLogger("turing.admin")

router = APIRouter(prefix="/admin", tags=["admin"])


async def _get_client_or_404(session: AsyncSession, client_id: uuid.UUID) -> Client:
    client = await tenants.get_client(session, client_id)
    if client is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "not_found",
                "message": f"No client with id '{client_id}'.",
            },
        )
    return client


# ── Client lifecycle ──────────────────────────────────────────────────────────


@router.post("/clients", response_model=ClientSummary, status_code=201)
async def create_client(
    body: CreateClientRequest,
    session: AsyncSession = Depends(get_session),
) -> ClientSummary:
    try:
        client = await tenants.admin_create_client(
            session,
            name=body.name,
            slug=body.slug,
            contact_email=body.contact_email,
            status=body.status,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=409, detail={"error": "conflict", "message": str(exc)}
        )
    return ClientSummary.model_validate(client, from_attributes=True)


@router.get("/clients", response_model=list[ClientSummary])
async def list_clients(
    status: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[ClientSummary]:
    clients = await tenants.list_clients(session, status=status)
    return [ClientSummary.model_validate(c, from_attributes=True) for c in clients]


@router.get("/clients/{client_id}", response_model=ClientSummary)
async def get_client(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> ClientSummary:
    client = await _get_client_or_404(session, client_id)
    return ClientSummary.model_validate(client, from_attributes=True)


@router.patch("/clients/{client_id}", response_model=ClientSummary)
async def update_client(
    client_id: uuid.UUID,
    body: UpdateClientRequest,
    session: AsyncSession = Depends(get_session),
) -> ClientSummary:
    client = await _get_client_or_404(session, client_id)
    fields = body.model_dump(exclude_unset=True)
    try:
        updated = await tenants.update_client(
            session,
            client,
            name=fields.get("name"),
            slug=fields.get("slug"),
            contact_email=fields.get("contact_email"),
            clear_email="contact_email" in fields and fields["contact_email"] is None,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=409, detail={"error": "conflict", "message": str(exc)}
        )
    return ClientSummary.model_validate(updated, from_attributes=True)


@router.delete("/clients/{client_id}", status_code=204, response_model=None)
async def delete_client(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> None:
    client = await _get_client_or_404(session, client_id)
    await tenants.delete_client(session, client)


@router.post("/clients/{client_id}/approve", response_model=ApproveResponse)
async def approve_client(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> ApproveResponse:
    client = await _get_client_or_404(session, client_id)
    if client.status not in {"pending", "rejected"}:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "invalid_state",
                "message": f"Client is already '{client.status}'. Only pending or rejected clients can be approved.",
            },
        )
    client, raw_key = await tenants.approve_client(session, client)
    await session.commit()

    return ApproveResponse(
        client_id=client.id,
        status=client.status,
        api_key=raw_key,
    )


@router.post("/clients/{client_id}/reject", response_model=ClientSummary)
async def reject_client(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> ClientSummary:
    client = await _get_client_or_404(session, client_id)
    rejected = await tenants.reject_client(client)
    return ClientSummary.model_validate(rejected, from_attributes=True)


@router.post("/clients/{client_id}/suspend", response_model=ClientSummary)
async def suspend_client(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> ClientSummary:
    client = await _get_client_or_404(session, client_id)
    suspended = await tenants.suspend_client(client)
    return ClientSummary.model_validate(suspended, from_attributes=True)


@router.post("/clients/{client_id}/reactivate", response_model=ClientSummary)
async def reactivate_client(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> ClientSummary:
    client = await _get_client_or_404(session, client_id)
    reactivated = await tenants.reactivate_client(client)
    return ClientSummary.model_validate(reactivated, from_attributes=True)


# ── API keys ──────────────────────────────────────────────────────────────────


@router.get("/clients/{client_id}/keys", response_model=list[KeySummary])
async def list_keys(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> list[ClientApiKey]:
    await _get_client_or_404(session, client_id)
    return await tenants.list_keys(session, client_id)


@router.post(
    "/clients/{client_id}/keys", response_model=IssueKeyResponse, status_code=201
)
async def issue_key(
    client_id: uuid.UUID,
    body: IssueKeyRequest,
    session: AsyncSession = Depends(get_session),
) -> IssueKeyResponse:
    client = await _get_client_or_404(session, client_id)
    raw_key, key_row = await tenants.issue_key(session, client, label=body.label)
    return IssueKeyResponse(key_id=key_row.id, api_key=raw_key)


@router.delete(
    "/clients/{client_id}/keys/{key_id}", status_code=204, response_model=None
)
async def revoke_key(
    client_id: uuid.UUID,
    key_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> None:
    key = await tenants.get_key(session, client_id, key_id)
    if key is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "message": f"No key with id '{key_id}'."},
        )
    tenants.revoke_key(key)


# ── Config ────────────────────────────────────────────────────────────────────


def _config_response(config: ClientConfig) -> ClientConfigResponse:
    return ClientConfigResponse(
        **{
            name: getattr(config, name)
            for name in ClientConfigResponse.model_fields
            if not name.endswith("_set")
        },
        webhook_secret_set=bool(config.webhook_secret_enc),
        voice_engine_api_key_set=bool(config.voice_engine_api_key_enc),
        analysis_llm_api_key_set=bool(config.analysis_llm_api_key_enc),
        google_api_key_set=bool(config.google_api_key_enc),
    )


@router.get("/clients/{client_id}/config", response_model=ClientConfigResponse)
async def get_config(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> ClientConfigResponse:
    await _get_client_or_404(session, client_id)
    config = await tenants.get_or_create_config(session, client_id)
    return _config_response(config)


@router.put("/clients/{client_id}/config", response_model=ClientConfigResponse)
async def update_config(
    client_id: uuid.UUID,
    body: ClientConfigUpdate,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ClientConfigResponse:
    await _get_client_or_404(session, client_id)

    fields = body.model_dump(exclude_unset=True)
    if "analysis_llm_provider" in fields and "analysis_llm_api_key" not in fields:
        current = await tenants.get_or_create_config(session, client_id)
        if (
            fields["analysis_llm_provider"] != current.analysis_llm_provider
            and current.analysis_llm_api_key_enc
        ):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "api_key_needed",
                    "message": "Another AI provider needs its own API key: "
                    "send analysis_llm_api_key too.",
                },
            )
    if "call_start_hour" in fields or "call_end_hour" in fields:
        current = await tenants.get_or_create_config(session, client_id)
        start = fields.get("call_start_hour", current.call_start_hour)
        if start >= fields.get("call_end_hour", current.call_end_hour):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_calling_hours",
                    "message": "call_start_hour must be before call_end_hour.",
                },
            )
    for name in (
        "voice_engine_api_key",
        "analysis_llm_api_key",
        "google_api_key",
        "webhook_secret",
    ):
        if name in fields:
            value = fields.pop(name)
            try:
                fields[f"{name}_enc"] = (
                    encrypt(value, settings.encryption_key) if value else None
                )
            except EncryptionError as exc:
                raise HTTPException(
                    status_code=500,
                    detail={"error": "encryption_failed", "message": str(exc)},
                ) from exc
    if "voice_engine_api_key_enc" in fields:
        fields["voice_account_id"] = None  # the next sync finds out whose key it is

    config = await tenants.update_config(session, client_id, **fields)
    await session.commit()
    await client_settings.refresh()
    return _config_response(config)


# ── Admin batch listing per client ───────────────────────────────────────────


@router.get("/clients/{client_id}/batches", response_model=list[BatchSummaryAdmin])
async def admin_list_client_batches(
    client_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=200, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
) -> list[BatchSummaryAdmin]:
    """List a client's batches, newest first.

    ``page_size`` defaults to 200 — the previous hardcoded cap — so a caller
    passing no params gets exactly what it got before. Paging makes rows beyond
    the first 200 reachable, which the fixed cap silently hid.
    """
    result = await session.execute(
        select(Batch)
        .where(Batch.client_id == client_id)
        .order_by(Batch.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return [
        BatchSummaryAdmin(
            id=b.id,
            voice_batch_id=b.voice_batch_id,
            agent_id=b.agent_id,
            status=b.status,
            total_count=b.total_count,
            scheduled_at=b.scheduled_at,
            created_at=b.created_at,
        )
        for b in result.scalars().all()
    ]


# ── Admin analytics mirrors ───────────────────────────────────────────────────


@router.get("/clients/{client_id}/analytics/overview", response_model=AnalyticsOverview)
async def admin_analytics_overview(
    client_id: uuid.UUID,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    batch_id: uuid.UUID | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> AnalyticsOverview:
    await _get_client_or_404(session, client_id)
    return await analytics_svc.get_overview(
        session,
        client_id,
        date_from=date_from,
        date_to=date_to,
        agent_id=agent_id,
        batch_id=batch_id,
    )


@router.get("/clients/{client_id}/analytics/by-agent", response_model=list[AgentStats])
async def admin_analytics_by_agent(
    client_id: uuid.UUID,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    batch_id: uuid.UUID | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> list[AgentStats]:
    await _get_client_or_404(session, client_id)
    return await analytics_svc.get_by_agent(
        session,
        client_id,
        date_from=date_from,
        date_to=date_to,
        batch_id=batch_id,
    )


@router.get("/clients/{client_id}/analytics/by-batch", response_model=list[BatchStats])
async def admin_analytics_by_batch(
    client_id: uuid.UUID,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> list[BatchStats]:
    await _get_client_or_404(session, client_id)
    return await analytics_svc.get_by_batch(
        session,
        client_id,
        date_from=date_from,
        date_to=date_to,
        agent_id=agent_id,
    )


@router.get(
    "/clients/{client_id}/analytics/timeseries", response_model=list[TimeseriesPoint]
)
async def admin_analytics_timeseries(
    client_id: uuid.UUID,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    batch_id: uuid.UUID | None = Query(default=None),
    granularity: str = Query(default="day", pattern="^(day|week)$"),
    session: AsyncSession = Depends(get_session),
) -> list[TimeseriesPoint]:
    await _get_client_or_404(session, client_id)
    return await analytics_svc.get_timeseries(
        session,
        client_id,
        date_from=date_from,
        date_to=date_to,
        agent_id=agent_id,
        batch_id=batch_id,
        granularity=granularity,
    )


# ── Agents ────────────────────────────────────────────────────────────────────


@router.get("/agents", response_model=list[CatalogAgentSummary])
async def list_catalog_agents(
    session: AsyncSession = Depends(get_session),
) -> list[CatalogAgentSummary]:
    rows = await agent_sync.list_catalog(session)
    return [
        CatalogAgentSummary(
            voice_agent_id=r.voice_agent_id,
            agent_name=r.agent_name,
            agent_status=r.agent_status,
            voice_account_id=r.voice_account_id,
            is_present=r.is_present,
            last_synced_at=r.last_synced_at,
        )
        for r in rows
    ]


@router.get("/agents/{agent_id}/variables", response_model=AgentVariables)
async def get_agent_variables_admin(
    agent_id: str,
    voice_engines: VoiceEngines = Depends(get_voice_engines),
    session: AsyncSession = Depends(get_session),
) -> AgentVariables:
    """Admin-scoped variables endpoint — uses X-Admin-Key, not X-API-Key."""
    voice_engine = await voice_engines.for_agent(session, agent_id)
    contract = await resolve_variables(voice_engine, agent_id, session=session)
    return AgentVariables(agent_id=agent_id, **contract)


@router.get("/clients/{client_id}/agents", response_model=list[ClientAgentSummary])
async def get_client_agents(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> list[ClientAgentSummary]:
    await _get_client_or_404(session, client_id)
    rows = await agent_sync.list_client_agent_config(session, client_id)
    return [
        ClientAgentSummary(
            voice_agent_id=cfg.voice_agent_id,
            enabled=cfg.enabled,
            display_name=cfg.display_name,
            variable_overrides=cfg.variable_overrides,
            agent_name=cat.agent_name if cat else None,
            is_present=cat.is_present if cat else None,
        )
        for cfg, cat in rows
    ]


@router.put("/clients/{client_id}/agents", status_code=204, response_model=None)
async def set_client_agents(
    client_id: uuid.UUID,
    body: SetAgentsRequest,
    session: AsyncSession = Depends(get_session),
) -> None:
    await _get_client_or_404(session, client_id)
    unknown = await agent_sync.unknown_agent_ids(
        session, client_id, body.voice_agent_ids
    )
    if unknown:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "unknown_agents",
                "message": "Some agents are not in this client's voice engine account.",
                "detail": unknown,
            },
        )
    await agent_sync.set_client_agents(session, client_id, body.voice_agent_ids)


@router.patch(
    "/clients/{client_id}/agents/{voice_agent_id}", status_code=204, response_model=None
)
async def patch_client_agent(
    client_id: uuid.UUID,
    voice_agent_id: str,
    body: AgentConfigUpdate,
    session: AsyncSession = Depends(get_session),
) -> None:
    await _get_client_or_404(session, client_id)
    fields = body.model_dump(exclude_unset=True)
    await agent_sync.update_client_agent_config(
        session, client_id, voice_agent_id, **fields
    )


# ── Agent catalog sync ────────────────────────────────────────────────────────


@router.post("/agents/sync", response_model=SyncResponse)
async def sync_agents(
    voice_engines: VoiceEngines = Depends(get_voice_engines),
    session: AsyncSession = Depends(get_session),
) -> SyncResponse:
    result = await agent_sync.sync_catalog(session, voice_engines)
    return SyncResponse(**result)


@router.get("/voice-engine/status", response_model=VoiceEngineStatusResponse)
async def voice_engine_status(
    voice_engines: VoiceEngines = Depends(get_voice_engines),
    settings: Settings = Depends(get_settings),
) -> VoiceEngineStatusResponse:
    """Try every key in use: all have to work. With several, the answers are per customer."""
    holders, problems = await voice_engines.key_holders()
    accounts: dict[str, Any] = {}
    for holder in holders:
        customers = ", ".join(holder.customer_ids)
        try:
            accounts[customers] = await holder.engine.get_user()
        except VoiceEngineError as exc:
            problems[customers] = str(exc) + (
                f" | body={exc.payload}" if exc.payload is not None else ""
            )
    if problems or not accounts:
        detail = "; ".join(f"{who}: {what}" for who, what in problems.items())
        return VoiceEngineStatusResponse(
            voice_engine="error",
            base_url=settings.voice_engine_base_url,
            detail=detail or "No client has a voice engine key yet.",
        )
    only = next(iter(accounts.values())) if len(accounts) == 1 else accounts
    return VoiceEngineStatusResponse(
        voice_engine="ok",
        base_url=settings.voice_engine_base_url,
        account=only if isinstance(only, dict) else {"data": only},
    )


# ── Phone number catalog ──────────────────────────────────────────────────────


@router.get("/phone-numbers", response_model=list[PhoneNumberCatalogSummary])
async def list_phone_number_catalog(
    session: AsyncSession = Depends(get_session),
) -> list[PhoneNumberCatalogSummary]:
    rows = await phone_number_sync.list_catalog(session)
    return [
        PhoneNumberCatalogSummary(
            id=r.id,
            phone_number=r.phone_number,
            telephony_provider=r.telephony_provider,
            rented=r.rented,
            renewal_at=r.renewal_at,
            voice_account_id=r.voice_account_id,
            is_present=r.is_present,
            last_synced_at=r.last_synced_at,
        )
        for r in rows
    ]


@router.post("/phone-numbers/sync", response_model=PhoneNumberSyncResponse)
async def sync_phone_numbers(
    voice_engines: VoiceEngines = Depends(get_voice_engines),
    session: AsyncSession = Depends(get_session),
) -> PhoneNumberSyncResponse:
    result = await phone_number_sync.sync_catalog(session, voice_engines)
    return PhoneNumberSyncResponse(**result)


@router.get(
    "/clients/{client_id}/phone-numbers",
    response_model=list[ClientPhoneNumberSummary],
)
async def get_client_phone_numbers(
    client_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> list[ClientPhoneNumberSummary]:
    await _get_client_or_404(session, client_id)
    pairs = await phone_number_sync.list_client_phone_numbers(session, client_id)
    return [
        ClientPhoneNumberSummary(
            id=catalog.id,
            phone_number=catalog.phone_number,
            telephony_provider=catalog.telephony_provider,
            rented=catalog.rented,
            is_present=catalog.is_present,
        )
        for assignment, catalog in pairs
    ]


@router.put("/clients/{client_id}/phone-numbers", status_code=204, response_model=None)
async def set_client_phone_numbers(
    client_id: uuid.UUID,
    body: SetPhoneNumbersRequest,
    session: AsyncSession = Depends(get_session),
) -> None:
    await _get_client_or_404(session, client_id)
    unknown = await phone_number_sync.unknown_phone_number_ids(
        session, client_id, body.phone_number_ids
    )
    if unknown:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "unknown_phone_numbers",
                "message": "Some phone numbers are not in this client's "
                "voice engine account.",
                "detail": [str(uid) for uid in unknown],
            },
        )
    await phone_number_sync.set_client_phone_numbers(
        session, client_id, body.phone_number_ids
    )


# ── Admin calls ───────────────────────────────────────────────────────────────


@router.post(
    "/clients/{client_id}/calls", response_model=MakeCallResponse, status_code=201
)
async def admin_make_call(
    client_id: uuid.UUID,
    body: MakeCallRequest,
    validate: bool | None = None,
    session: AsyncSession = Depends(get_session),
    voice_engines: VoiceEngines = Depends(get_voice_engines),
) -> MakeCallResponse:
    """Place a call on a client's behalf from the operator console.

    The operator session carries no tenant API key, so the client is named in
    the path.
    """
    client = await _get_client_or_404(session, client_id)
    # The tenant path rejects non-active clients during key auth (app/auth.py);
    # naming the client in the path bypasses that, so re-assert it here.
    if client.status != "active":
        raise HTTPException(
            status_code=403,
            detail={
                "error": "client_inactive",
                "message": f"Client is '{client.status}'. Calls can only be "
                "placed for active clients.",
            },
        )
    return await place_call(
        session,
        client_id=client_id,
        body=body,
        voice_engine=await voice_engines.for_client(client_id),
        validate=validate,
    )


def _admin_call_analysis(analysis: CallAnalysis | None) -> CallAnalysisResult | None:
    return CallAnalysisResult.from_model(analysis)


async def _admin_from_number(session: AsyncSession, call: Call) -> str | None:
    """Resolve a single call's from_number.

    Only used by the single-call detail route, where one extra lookup is not an
    N+1. List routes must eager-load ``Call.batch`` instead — and must, because
    the detail route's loader does not populate the relationship, so touching
    ``call.batch`` there would lazy-load and raise MissingGreenlet under async.
    """
    if call.from_number is not None or call.batch_id is None:
        return call.from_number
    batch = await session.get(Batch, call.batch_id)
    return batch.from_number if batch else None


@router.get("/clients/{client_id}/calls", response_model=CallListResponse)
async def admin_list_client_calls(
    client_id: uuid.UUID,
    agent_id: str | None = Query(default=None),
    batch_id: uuid.UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    call_outcome: str | None = Query(
        default=None, description="Granular call outcome, e.g. 'scheduled_booking'."
    ),
    disposition_status: str | None = Query(
        default=None, description="Disposition status, e.g. 'Follow Up'."
    ),
    urgency: str | None = Query(default=None),
    q: str | None = Query(
        default=None, description="Substring search on contact number."
    ),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
) -> CallListResponse:
    await _get_client_or_404(session, client_id)
    filters = [Call.client_id == client_id]
    if agent_id:
        filters.append(Call.agent_id == agent_id)
    if batch_id:
        filters.append(Call.batch_id == batch_id)
    if status:
        filters.append(Call.status == status)
    if call_outcome:
        filters.append(CallAnalysis.call_outcome == call_outcome)
    if disposition_status:
        filters.append(CallAnalysis.disposition_status == disposition_status)
    if urgency:
        filters.append(CallAnalysis.urgency == urgency)
    if q:
        filters.append(Call.contact_number.ilike(f"%{q}%"))
    if date_from:
        filters.append(Call.created_at >= date_from)
    if date_to:
        filters.append(Call.created_at <= date_to)

    needs_analysis_join = bool(call_outcome or disposition_status or urgency)

    count_query = select(func.count()).select_from(Call)
    page_query = select(Call).options(*CALL_LIST_OPTIONS)
    if needs_analysis_join:
        count_query = count_query.join(CallAnalysis, CallAnalysis.call_id == Call.id)
        page_query = page_query.join(CallAnalysis, CallAnalysis.call_id == Call.id)

    total = (await session.execute(count_query.where(*filters))).scalar_one()

    rows = await session.execute(
        page_query.where(*filters)
        .order_by(Call.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    calls = list(rows.scalars().all())

    items: list[CallListItem] = []
    for call in calls:
        items.append(
            CallListItem(
                call_id=call.voice_call_id,
                agent_id=call.agent_id,
                batch_id=call.batch_id,
                contact_number=call.contact_number,
                from_number=call.from_number
                or (call.batch.from_number if call.batch else None),
                status=call.status,
                duration=call.duration,
                cost=call.cost,
                hangup_reason=call.hangup_reason,
                recording_url=call.recording_url,
                created_at=call.created_at.isoformat() if call.created_at else None,
                analysis=_admin_call_analysis(call.analysis),
            )
        )

    return CallListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.get("/clients/{client_id}/calls/{call_id}", response_model=CallDetail)
async def admin_get_call(
    client_id: uuid.UUID,
    call_id: str,
    session: AsyncSession = Depends(get_session),
) -> CallDetail:
    client = await _get_client_or_404(session, client_id)
    call = await get_call_by_voice_id(session, client_id, call_id)
    if call is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "message": f"No call with id '{call_id}'."},
        )
    analysis_row = (
        await session.execute(
            select(CallAnalysis).where(CallAnalysis.call_id == call.id)
        )
    ).scalar_one_or_none()

    refined_transcript, refined_status = describe_refinement(
        call, await tenants.get_config(session, client_id)
    )
    batch = await session.get(Batch, call.batch_id) if call.batch_id else None

    return CallDetail(
        customer_id=client.slug,
        center_id=batch.center_id if batch else None,
        patient_id=call.patient_id,
        call_id=call.voice_call_id,
        agent_id=call.agent_id,
        batch_id=call.batch_id,
        contact_number=call.contact_number,
        from_number=await _admin_from_number(session, call),
        status=call.status,
        duration=call.duration,
        cost=call.cost,
        hangup_reason=call.hangup_reason,
        recording_url=call.recording_url,
        created_at=call.created_at.isoformat() if call.created_at else None,
        analysis=_admin_call_analysis(analysis_row),
        transcript=call.transcript,
        extracted_data=call.extracted_data,
        patient_ref=call.patient_ref,
        retry_count=call.retry_count,
        refined_transcript=refined_transcript,
        refined_transcript_status=refined_status,
    )


@router.post(
    "/clients/{client_id}/calls/{call_id}/analyze", response_model=CallAnalysisResult
)
async def admin_analyze_call(
    client_id: uuid.UUID,
    call_id: str,
    session: AsyncSession = Depends(get_session),
) -> CallAnalysisResult:
    await _get_client_or_404(session, client_id)
    call = await get_call_by_voice_id(session, client_id, call_id)
    if call is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "message": f"No call with id '{call_id}'."},
        )
    if not call.transcript:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "no_transcript",
                "message": "Call has no transcript — analysis is not possible.",
            },
        )
    client_config = await client_settings.get(client_id)
    analysis = await _analyze_call(session, call, client_config)
    if analysis is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "analysis_failed",
                "message": "LLM analysis failed. Check API key configuration.",
            },
        )
    result = CallAnalysisResult.from_model(analysis)
    assert result is not None  # analysis is non-None here
    return result
