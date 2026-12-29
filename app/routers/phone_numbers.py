from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import TenantContext
from app.db.session import get_session
from app.dependencies import get_current_tenant
from app.schemas.phone_numbers import PhoneNumber, PhoneNumbersResponse
from app.services import client_settings, phone_number_sync

router = APIRouter(prefix="/phone-numbers", tags=["phone-numbers"])


@router.get("", response_model=PhoneNumbersResponse)
async def list_phone_numbers(
    tenant: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_session),
) -> PhoneNumbersResponse:
    assigned = await phone_number_sync.get_assigned_numbers(session, tenant.client_id)
    numbers = [PhoneNumber(phone_number=n) for n in assigned]

    config = await client_settings.get(tenant.client_id)
    return PhoneNumbersResponse(
        default_from_number=config.default_from_number or None,
        phone_numbers=numbers,
    )
