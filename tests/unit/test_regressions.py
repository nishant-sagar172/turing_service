"""Regression tests: desired POST-FIX behaviour for known findings.

Each test below is a genuine, correct assertion of what the code *should* do.
They are expected to FAIL against the current, unfixed code — hence
``xfail(strict=False)``. When the corresponding fix lands elsewhere in this
review wave, these should flip to XPASS with no changes needed here.

Do not use ``strict=True``: these are safety nets for work-in-progress fixes,
not enforcement that a fix landed on a particular day.
"""

from __future__ import annotations

import asyncio
from typing import Any


from app.core.voice_engine import VoiceEngineClient
from app.services.store import _call_fields_from_execution

# ---------------------------------------------------------------------------
# B-3: cost mapping must not raise on a non-numeric total_cost, and must not
# silently treat a bool as a number.
# ---------------------------------------------------------------------------


def test_cost_is_none_not_raise_for_string_total_cost() -> None:
    fields = _call_fields_from_execution({"total_cost": "12.5"})
    assert fields["cost"] is None


def test_cost_is_none_for_bool_total_cost() -> None:
    # bool is a subclass of int in Python; True / 100 == 0.01 today, which is
    # a bogus cost that must never be stored.
    fields = _call_fields_from_execution({"total_cost": True})
    assert fields["cost"] is None


# ---------------------------------------------------------------------------
# B-4: schedule_batch's multipart form serialization must render booleans as
# lowercase JSON-style strings and dict/list values as JSON, not repr().
# ---------------------------------------------------------------------------


def test_schedule_batch_serializes_bool_and_json_values_correctly() -> None:
    captured: dict[str, Any] = {}

    async def fake_request(*_args: Any, **kwargs: Any) -> Any:
        captured["files"] = kwargs.get("files")
        return {}

    # base_url is a required parameter (B-14: Settings is the single source of
    # truth for the vendor URL, so the client no longer carries a default).
    client = VoiceEngineClient(api_key="test-key", base_url="https://example.invalid")
    client.request = fake_request  # type: ignore[method-assign]

    asyncio.run(
        client.schedule_batch(
            "batch-1",
            {"is_recurring": True, "meta": {"a": 1}, "tags": [1, 2]},
        )
    )

    files = captured["files"]
    assert files["is_recurring"] == (None, "true")
    assert files["meta"] == (None, '{"a": 1}')
    assert files["tags"] == (None, "[1, 2]")
