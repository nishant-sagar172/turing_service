"""Each client's own settings: what the console may send, and what it gets back."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.db.models import ClientConfig
from app.routers.admin import _config_response
from app.schemas.admin import ClientConfigUpdate

_VALUES: dict[str, Any] = {
    "analysis_llm_provider": "openai",
    "analysis_llm_model": "gpt-5.6-luna",
    "default_workflow_code": "opd",
    "analysis_max_attempts": 3,
    "analysis_retry_delay_seconds": 1.0,
    "analysis_hold_hours": 24,
    "webhook_timeout_seconds": 10.0,
    "webhook_max_failures": 3,
    "results_per_pass": 200,
    "results_lookback_days": 7,
}


@pytest.mark.parametrize("name", _VALUES)
def test_a_setting_every_client_needs_cannot_be_emptied(name: str) -> None:
    with pytest.raises(ValidationError, match=name):
        ClientConfigUpdate.model_validate({name: None})


def test_only_what_is_sent_changes_and_the_rest_can_be_emptied() -> None:
    body = ClientConfigUpdate.model_validate(
        {"results_per_pass": 50, "webhook_url": None}
    )
    assert body.model_dump(exclude_unset=True) == {
        "results_per_pass": 50,
        "webhook_url": None,
    }


def test_the_answer_has_every_setting_and_no_secret() -> None:
    config = ClientConfig(
        **_VALUES, webhook_secret="s3cret", analysis_llm_api_key_enc="encrypted"
    )
    answer = _config_response(config).model_dump()
    assert {name: answer[name] for name in _VALUES} == _VALUES
    assert answer["webhook_secret_set"] and answer["analysis_llm_api_key_set"]
    assert "s3cret" not in str(answer) and "encrypted" not in str(answer)
