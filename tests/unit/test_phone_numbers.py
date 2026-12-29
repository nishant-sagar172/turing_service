"""A caller number is used only when it is the client's own."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.auth import TenantContext
from app.db.models import ClientConfig
from app.routers import batches
from app.schemas.batches import CreateBatchRequest
from app.schemas.calls import MakeCallRequest
from app.services import agent_sync, call_placement, client_settings, phone_number_sync

CLIENT = uuid.UUID(int=1)
CONFIG = ClientConfig(client_id=CLIENT, default_from_number="+911111111111")
ANOTHERS = "+913333333333"


@pytest.fixture(autouse=True)
def _own_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    own = AsyncMock(return_value=["+912222222222"])
    monkeypatch.setattr(phone_number_sync, "get_assigned_numbers", own)
    monkeypatch.setattr(client_settings, "get", AsyncMock(return_value=CONFIG))
    monkeypatch.setattr(agent_sync, "variables_if_enabled", AsyncMock(return_value={}))


@pytest.mark.parametrize(
    "numbers",
    [
        [],
        ["+911111111111"],
        ["+912222222222"],
        ["+91 22222 22222", "911111111111"],
    ],
)
def test_the_clients_own_numbers_are_accepted(numbers: list[str]) -> None:
    asyncio.run(
        phone_number_sync.refuse_unassigned_numbers(MagicMock(), CONFIG, numbers)
    )


@pytest.mark.parametrize("numbers", [[ANOTHERS], ["+912222222222", ANOTHERS], [""]])
@pytest.mark.parametrize("default", ["+911111111111", None])
def test_another_number_is_refused(numbers: list[str], default: str | None) -> None:
    config = ClientConfig(client_id=CLIENT, default_from_number=default)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(
            phone_number_sync.refuse_unassigned_numbers(MagicMock(), config, numbers)
        )
    assert refused.value.status_code == 403


def test_a_campaign_with_anothers_number_never_reaches_the_voice_engine() -> None:
    engine = AsyncMock()
    body = CreateBatchRequest(
        agent_id="a",
        recipients=[{"contact_number": "+914", "kalaam_patient_id": ""}],
        from_phone_numbers=[ANOTHERS],
    )
    tenant = TenantContext(CLIENT, "hospital", "Hospital", "active")
    with pytest.raises(HTTPException) as refused:
        asyncio.run(
            batches.create_batch(
                body, False, tenant, uuid.UUID(int=2), engine, MagicMock(), MagicMock()
            )
        )
    assert refused.value.detail["error"] == "phone_number_not_assigned"  # type: ignore[index]
    assert not engine.method_calls


def test_a_single_call_with_anothers_number_never_reaches_the_voice_engine() -> None:
    engine = AsyncMock()
    body = MakeCallRequest(
        agent_id="a",
        recipient_phone_number="+914444444444",
        from_phone_number=ANOTHERS,
    )
    with pytest.raises(HTTPException) as refused:
        asyncio.run(
            call_placement.place_call(
                MagicMock(), client_id=CLIENT, body=body, voice_engine=engine
            )
        )
    assert refused.value.status_code == 403
    assert not engine.method_calls
