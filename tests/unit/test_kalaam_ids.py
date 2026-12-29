"""Every Kalaam request names its customer, centre and patient, and every result returns them."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.db.session as db_session
from app import middleware
from app.auth import TenantContext
from app.db.models import Batch, Call, ClientConfig
from app.dependencies import get_center_id, require_patient_id
from app.routers import calls
from app.schemas.admin import CreateClientRequest
from app.schemas.batches import CreateBatchRequest
from app.services.outcome_notifier import build_batch_event, build_outcome
from app.services.store import extract_patient_id

CENTER, PATIENT = uuid.UUID(int=1), uuid.UUID(int=2)
NAMED = {"X-API-Key": "k", "X-Customer-Id": "hospital", "X-Center-Id": str(CENTER)}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    @contextlib.asynccontextmanager
    async def _session() -> AsyncIterator[None]:
        yield None

    async def _resolve(_session: Any, _key: str) -> TenantContext:
        return TenantContext(uuid.UUID(int=3), "hospital", "Hospital", "active")

    monkeypatch.setattr(db_session, "get_session_factory", lambda: _session)
    monkeypatch.setattr(middleware, "resolve_api_key", _resolve)
    app = FastAPI()
    app.add_middleware(middleware.AuthMiddleware)

    @app.get("/v1/batches")
    async def _batches(center_id: uuid.UUID = Depends(get_center_id)) -> str:
        return str(center_id)

    @app.get("/v1/calls/x", dependencies=[Depends(require_patient_id)])
    async def _call() -> str:
        return "ok"

    return TestClient(app)


def test_a_named_request_is_taken_in_its_centre(client: TestClient) -> None:
    assert client.get("/v1/batches", headers=NAMED).json() == str(CENTER)


@pytest.mark.parametrize(
    ("changed", "status", "error"),
    [
        ({"X-Customer-Id": ""}, 400, "missing_customer_id"),
        ({"X-Customer-Id": "another"}, 403, "wrong_customer"),
        ({"X-Center-Id": ""}, 400, "missing_center_id"),
        ({"X-Center-Id": "main"}, 400, "missing_center_id"),
    ],
)
def test_an_unnamed_or_misnamed_request_is_refused(
    client: TestClient, changed: dict[str, str], status: int, error: str
) -> None:
    response = client.get("/v1/batches", headers=NAMED | changed)
    assert (response.status_code, response.json()["error"]) == (status, error)


@pytest.mark.parametrize(
    ("patient", "status"), [(str(PATIENT), 200), ("none", 200), ("", 400), ("x", 400)]
)
def test_a_request_about_one_call_names_its_patient(
    client: TestClient, patient: str, status: int
) -> None:
    headers = NAMED | {"X-Patient-Id": patient}
    assert client.get("/v1/calls/x", headers=headers).status_code == status


@pytest.mark.parametrize("patient", [str(PATIENT), ""])
def test_every_recipient_names_its_patient_or_none(patient: str) -> None:
    row = {"contact_number": "+911", "kalaam_patient_id": patient}
    assert CreateBatchRequest(agent_id="a", recipients=[row]).recipients == [row]


@pytest.mark.parametrize("row", [{}, {"kalaam_patient_id": "UH-1"}])
def test_a_recipient_without_a_patient_id_is_refused(row: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="kalaam_patient_id"):
        CreateBatchRequest(agent_id="a", recipients=[{"contact_number": "+911"} | row])


@pytest.mark.parametrize("container", ["recipient_data", "user_data"])
def test_the_patient_comes_back_from_the_voice_engine(container: str) -> None:
    row = {"kalaam_patient_id": str(PATIENT)}
    assert extract_patient_id({"context_details": {container: row}}) == PATIENT
    row["kalaam_patient_id"] = ""
    assert extract_patient_id({"context_details": {container: row}}) is None


def test_results_carry_the_customer_centre_and_patient() -> None:
    batch = Batch(center_id=CENTER)
    outcome = build_outcome(
        Call(patient_id=PATIENT, batch=batch), "b", customer_id="hospital"
    )
    named = {"customer_id": "hospital", "center_id": str(CENTER)}
    assert outcome.items() >= {**named, "patient_id": str(PATIENT)}.items()
    event = build_batch_event(batch, customer_id="hospital", calls_closed_as="failed")
    assert event.items() >= {**named, "calls_closed_as": "failed"}.items()


def test_the_customer_id_is_kept_as_kalaam_sends_it() -> None:
    assert CreateClientRequest(name="Max", slug=" Max_Delhi ").slug == "max_delhi"
    with pytest.raises(ValidationError):
        CreateClientRequest(name="Max", slug="max delhi")


@pytest.mark.parametrize("batch", [Batch(center_id=CENTER, from_number="+91"), None])
def test_one_calls_details_carry_the_customer_centre_and_patient(
    monkeypatch: pytest.MonkeyPatch, batch: Batch | None
) -> None:
    call = Call(agent_id="a", status="completed", patient_id=PATIENT, batch=batch)
    monkeypatch.setattr(calls, "get_call_by_voice_id", AsyncMock(return_value=call))
    monkeypatch.setattr(
        calls.client_settings, "get", AsyncMock(return_value=ClientConfig())
    )
    tenant = TenantContext(uuid.UUID(int=3), "hospital", "Hospital", "active")
    detail = asyncio.run(
        calls.get_call("x", MagicMock(), tenant, MagicMock(), MagicMock(), MagicMock())
    )
    assert (detail.customer_id, detail.patient_id) == ("hospital", PATIENT)
    assert detail.center_id == (CENTER if batch else None)
