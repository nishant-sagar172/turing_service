"""Call-date anchor, weekday name, prompt wording and dropped-value logging."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timezone

import pytest

from app.db.models import Call
from app.services import analysis as analysis_service
from app.services import analysis_prompt

LATE_UTC = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)  # IST 2026-12-16
EARLY_UTC = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)


def _call(
    created_at: datetime | None = None, updated_at: datetime | None = None
) -> Call:
    return Call(
        id=uuid.uuid4(),
        client_id=uuid.uuid4(),
        agent_id="a",
        status="completed",
        transcript="hello",
        created_at=created_at,
        updated_at=updated_at,
    )


def test_anchor_prefers_last_status_update() -> None:
    call = _call(created_at=EARLY_UTC, updated_at=LATE_UTC)

    assert analysis_prompt.call_datetime_ist(call).date() == date(2026, 12, 16)


def test_a_retry_after_midnight_keeps_the_day_the_call_ended() -> None:
    call = _call(created_at=EARLY_UTC, updated_at=LATE_UTC)
    call.ended_at = datetime(2026, 12, 15, 17, 30, tzinfo=timezone.utc)  # 23:00 IST

    assert analysis_prompt.call_datetime_ist(call).date() == date(2026, 12, 15)


def test_anchor_falls_back_to_created_at() -> None:
    assert analysis_prompt.call_datetime_ist(_call(created_at=LATE_UTC)).date() == date(
        2026, 12, 16
    )


def test_naive_timestamp_is_treated_as_utc() -> None:
    naive = LATE_UTC.replace(tzinfo=None)

    assert analysis_prompt.call_datetime_ist(_call(updated_at=naive)).date() == date(
        2026, 12, 16
    )


def test_missing_timestamps_fall_back_to_now() -> None:
    expected = analysis_prompt.call_datetime_ist(
        _call(created_at=datetime.now(timezone.utc))
    ).date()

    assert analysis_prompt.call_datetime_ist(_call()).date() == expected


def test_weekday_name_is_english() -> None:
    content = analysis_prompt.build_user_content(_call(created_at=LATE_UTC))

    assert content.startswith("CALL DATE (IST): 2026-12-16 (Wednesday)")


def test_follow_up_prompt_mentions_no_fixed_booking() -> None:
    assert "to visit, without a fixed booking." in analysis_prompt._RULES


def test_dropped_values_log_field_and_reason_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "9999-secret-value"
    with caplog.at_level(logging.DEBUG, logger="turing.analysis"):
        fields = analysis_service._extract_human_fields(
            {
                "follow_up_date": secret,
                "appointment_date": "2020-01-01",
                "appointment_time": secret,
                "not_interested_reason": secret,
            },
            "scheduled_booking",
            date(2026, 12, 16),
        )

    assert fields["follow_up_date"] is None
    assert fields["appointment_date"] is None
    assert fields["appointment_time"] is None
    assert fields["not_interested_reason"] is None
    assert secret not in caplog.text
    for name in ("follow_up_date", "appointment_date", "appointment_time"):
        assert name in caplog.text


def test_null_values_are_not_logged_as_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="turing.analysis"):
        analysis_service._extract_human_fields({}, "follow_up", date(2026, 12, 16))

    assert "Dropped" not in caplog.text
