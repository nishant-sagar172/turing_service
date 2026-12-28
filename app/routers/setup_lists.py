"""A centre's task types, outcomes and reasons, sent by its Kalaam (/v1/setup-lists)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import TenantContext
from app.db.session import get_session
from app.dependencies import get_center_id, get_current_tenant
from app.schemas.setup_lists import SetupListsSaved, SetupListsUpdate
from app.services.setup_lists import save_setup_lists

router = APIRouter(prefix="/setup-lists", tags=["setup lists"])


@router.put("", response_model=SetupListsSaved)
async def update_setup_lists(
    body: SetupListsUpdate,
    tenant: TenantContext = Depends(get_current_tenant),
    center_id: uuid.UUID = Depends(get_center_id),
    session: AsyncSession = Depends(get_session),
) -> SetupListsSaved:
    saved = await save_setup_lists(session, tenant.client_id, center_id, body)
    return SetupListsSaved(saved=saved)
