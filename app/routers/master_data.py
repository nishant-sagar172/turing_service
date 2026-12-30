"""Each centre's master data, sent by the app that owns it, today its Kalaam
(/v1/master-data): one endpoint a kind."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import TenantContext
from app.db.session import get_session
from app.dependencies import get_center_id, get_current_tenant
from app.schemas.master_data import (
    CenterDetailsUpdate,
    EscalationTypesUpdate,
    MasterDataSaved,
    MasterDataUpdate,
    OutcomesUpdate,
    PathwaysUpdate,
    TaskTypesUpdate,
)
from app.services.client_settings import MasterDataKind
from app.services.master_data import save_master_data

router = APIRouter(prefix="/master-data", tags=["master data"])


class _Center:
    """The centre the request names, of the client whose key it carries."""

    def __init__(
        self,
        tenant: TenantContext = Depends(get_current_tenant),
        center_id: uuid.UUID = Depends(get_center_id),
        session: AsyncSession = Depends(get_session),
    ) -> None:
        self._session, self._client_id = session, tenant.client_id
        self._center_id = center_id

    async def save(
        self, kind: MasterDataKind, update: MasterDataUpdate
    ) -> MasterDataSaved:
        saved = await save_master_data(
            self._session, self._client_id, self._center_id, kind, update
        )
        return MasterDataSaved(saved=saved)


Center = Annotated[_Center, Depends()]


@router.put("/center-details")
async def update_center_details(
    body: CenterDetailsUpdate, center: Center
) -> MasterDataSaved:
    return await center.save("center_details", body)


@router.put("/pathways")
async def update_pathways(body: PathwaysUpdate, center: Center) -> MasterDataSaved:
    return await center.save("pathways", body)


@router.put("/task-types")
async def update_task_types(body: TaskTypesUpdate, center: Center) -> MasterDataSaved:
    return await center.save("task_types", body)


@router.put("/outcomes")
async def update_outcomes(body: OutcomesUpdate, center: Center) -> MasterDataSaved:
    return await center.save("outcomes", body)


@router.put("/escalation-types")
async def update_escalation_types(
    body: EscalationTypesUpdate, center: Center
) -> MasterDataSaved:
    return await center.save("escalation_types", body)
