"""Each client's own settings: what the console may send, and what it gets back."""

from __future__ import annotations

import types
import uuid
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.core.encryption import encrypt
from app.db.models import ClientConfig
from app.routers.admin import _config_response
from app.schemas.admin import ClientConfigUpdate
from app.services import client_settings

_VALUES: dict[str, Any] = {
    "analysis_llm_provider": "openai",
    "analysis_llm_model": "gpt-5.6-luna",
    "default_workflow_code": "opd",
    "validate_agent_variables": False,
    "voice_engine_timeout_seconds": 30.0,
    "voice_engine_max_attempts": 3,
    "voice_engine_retry_delay_seconds": 0.5,
    "analysis_max_tokens": 2048,
    "analysis_max_attempts": 3,
    "analysis_retry_delay_seconds": 1.0,
    "analysis_hold_hours": 24,
    "webhook_timeout_seconds": 10.0,
    "webhook_max_failures": 3,
    "results_per_pass": 200,
    "results_lookback_days": 7,
    "call_start_hour": 9,
    "call_end_hour": 20,
}


_KEYS = ("voice_engine_api_key", "analysis_llm_api_key")


@pytest.mark.parametrize("name", [*_VALUES, *_KEYS])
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
        **_VALUES,
        webhook_secret_enc="encrypted",
        voice_engine_api_key_enc="encrypted",
        analysis_llm_api_key_enc="encrypted",
        google_api_key_enc="encrypted",
    )
    answer = _config_response(config).model_dump()
    assert {name: answer[name] for name in _VALUES} == _VALUES
    assert answer["webhook_secret_set"] and answer["analysis_llm_api_key_set"]
    assert answer["voice_engine_api_key_set"] and answer["google_api_key_set"]
    assert "encrypted" not in str(answer)


def test_a_missing_or_unreadable_key_is_named_and_nothing_replaces_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = types.SimpleNamespace(encryption_key=Fernet.generate_key().decode())
    monkeypatch.setattr(client_settings, "get_settings", lambda: server)
    config = ClientConfig(client_id=uuid.uuid4())
    assert client_settings.secret(config, "webhook_secret") is None
    with pytest.raises(client_settings.SettingMissingError, match="voice_engine_api_k"):
        client_settings.required_secret(config, "voice_engine_api_key")

    config.webhook_secret_enc = encrypt("s", Fernet.generate_key().decode())
    with pytest.raises(client_settings.SettingMissingError, match="webhook_secret"):
        client_settings.secret(config, "webhook_secret")
    config.webhook_secret_enc = encrypt("s", server.encryption_key)
    assert client_settings.secret(config, "webhook_secret") == "s"
