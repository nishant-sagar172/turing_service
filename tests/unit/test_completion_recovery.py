"""What happens when the AI, the voice engine or one client's webhook is down."""

from __future__ import annotations

import types
import uuid
from typing import Any, cast

import pytest

from app.db.models import Call, ClientConfig
from app.services import (
    agent_sync,
    analysis,
    call_sync,
    client_settings,
    phone_number_sync,
)
from app.services.voice_engines import AccountItems, AccountsRead


class _ApiError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(str(status_code))
        self.status_code = status_code


def _classify_with_error(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    attempts: int = 3,
    tried: list[int] | None = None,
) -> Any:
    async def _fail(*_args: Any) -> dict[str, Any]:
        if tried is not None:
            tried.append(status_code)
        raise _ApiError(status_code)

    monkeypatch.setattr(analysis, "_call_openai", _fail)
    monkeypatch.setattr(client_settings, "decrypt", lambda stored, _key: stored)
    config = ClientConfig(
        analysis_llm_provider="openai",
        analysis_llm_model="gpt-5.6-luna",
        analysis_llm_api_key_enc="k",
        analysis_max_attempts=attempts,
        analysis_retry_delay_seconds=0,
    )
    call = Call(id=uuid.uuid4(), status="completed", transcript="hello")
    return analysis.classify_transcript(call, "opd", config)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 403, 429, 500, 503])
async def test_provider_outage_asks_for_a_later_retry(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    with pytest.raises(analysis.AnalysisUnavailable):
        await _classify_with_error(monkeypatch, status_code)


@pytest.mark.asyncio
async def test_rejected_request_is_not_retried_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await _classify_with_error(monkeypatch, 400) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("attempts", [1, 4])
async def test_each_client_has_its_own_number_of_attempts(
    monkeypatch: pytest.MonkeyPatch, attempts: int
) -> None:
    tried: list[int] = []
    with pytest.raises(analysis.AnalysisUnavailable):
        await _classify_with_error(monkeypatch, 503, attempts, tried)
    assert len(tried) == attempts


@pytest.mark.asyncio
async def test_failing_clients_are_left_after_their_own_limit_and_others_are_sent() -> (
    None
):
    down, patient, healthy = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    owed = [call_sync.Owed(down, uuid.uuid4(), 3) for _ in range(20)]
    owed += [call_sync.Owed(patient, uuid.uuid4(), 6) for _ in range(20)]
    owed += [call_sync.Owed(healthy, uuid.uuid4(), 3) for _ in range(5)]
    healthy_ids = {item.row_id for item in owed if item.client_id == healthy}
    tried: list[uuid.UUID] = []

    async def _send(item_id: uuid.UUID) -> bool:
        tried.append(item_id)
        return item_id in healthy_ids

    assert await call_sync._send_owed(owed, _send, 10) == 5
    assert healthy_ids <= set(tried)
    assert len(tried) == 5 + 3 + 6


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [{"message": "try later"}, [], [None], None])
async def test_an_odd_catalog_reply_changes_nothing(reply: Any) -> None:
    async def _read(*_args: Any) -> AccountsRead:
        return AccountsRead([AccountItems("account", reply)], [], None)

    engines = cast(Any, types.SimpleNamespace(read_accounts=_read))
    unused_session = cast(Any, None)
    nothing = {"synced": 0, "removed": 0, "not_read": []}
    assert await agent_sync.sync_catalog(unused_session, engines) == nothing
    assert await phone_number_sync.sync_catalog(unused_session, engines) == nothing
