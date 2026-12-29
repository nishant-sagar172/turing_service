from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.services.workflows import WORKFLOW_CODE_PATTERN


CustomerId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, pattern=r"(?i)^[a-z0-9][a-z0-9_-]{0,127}$"
    ),
]


class CreateClientRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    slug: CustomerId | None = Field(
        default=None, description="Customer ID: the CLIENT_NAME of its Kalaam."
    )
    contact_email: EmailStr | None = Field(default=None)
    status: str = Field(default="pending", pattern=r"^(pending|active)$")


class UpdateClientRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    slug: CustomerId | None = None
    contact_email: EmailStr | None = Field(default=None)

    @field_validator("contact_email", mode="before")
    @classmethod
    def allow_empty_email(cls, v: object) -> object:
        # empty string clears the field; non-empty is validated by EmailStr
        return None if v == "" else v


class ClientSummary(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    contact_email: str | None
    status: str
    created_at: datetime
    approved_at: datetime | None


class ApproveResponse(BaseModel):
    client_id: uuid.UUID
    status: str
    api_key: str


class KeySummary(BaseModel):
    id: uuid.UUID
    key_prefix: str
    label: str | None
    status: str
    last_used_at: datetime | None
    created_at: datetime


class IssueKeyRequest(BaseModel):
    label: str | None = Field(default=None, max_length=128)


class IssueKeyResponse(BaseModel):
    key_id: uuid.UUID
    api_key: str


class ClientConfigUpdate(BaseModel):
    default_from_number: str | None = None
    webhook_url: str | None = None
    webhook_secret: str | None = Field(default=None, max_length=128)
    # These always have a value: omit one to leave it, null is refused.
    # Ranges are the console's to enforce.
    analysis_llm_provider: str | None = None
    analysis_llm_model: str | None = None
    default_workflow_code: str | None = Field(
        default=None, pattern=WORKFLOW_CODE_PATTERN
    )
    analysis_max_attempts: int | None = None
    analysis_retry_delay_seconds: float | None = None
    analysis_hold_hours: int | None = None
    webhook_timeout_seconds: float | None = None
    webhook_max_failures: int | None = None
    results_per_pass: int | None = None
    no_response_hours: int | None = Field(default=None, ge=1)
    validate_agent_variables: bool | None = None
    voice_engine_timeout_seconds: float | None = None
    voice_engine_max_attempts: int | None = None
    voice_engine_retry_delay_seconds: float | None = None
    call_start_hour: int | None = Field(default=None, ge=0, le=23)
    call_end_hour: int | None = Field(default=None, ge=0, le=23)
    analysis_max_tokens: int | None = None
    # Write-only, like webhook_secret: stored encrypted, never returned in responses
    voice_engine_api_key: str | None = None
    analysis_llm_api_key: str | None = None
    google_api_key: str | None = None

    @model_validator(mode="after")
    def refuse_empty_settings(self) -> ClientConfigUpdate:
        may_be_empty = {
            "default_from_number",
            "webhook_url",
            "webhook_secret",
            "google_api_key",
        }
        empty = sorted(
            name
            for name in self.model_fields_set - may_be_empty
            if getattr(self, name) in (None, "")
        )
        if empty:
            raise ValueError(f"needs a value: {', '.join(empty)}")
        return self


class ClientConfigResponse(BaseModel):
    default_from_number: str | None
    webhook_url: str | None
    webhook_secret_set: bool
    validate_agent_variables: bool
    voice_engine_api_key_set: bool
    voice_account_id: str | None
    voice_engine_timeout_seconds: float
    voice_engine_max_attempts: int
    voice_engine_retry_delay_seconds: float
    call_start_hour: int
    call_end_hour: int
    analysis_llm_provider: str
    analysis_llm_model: str
    analysis_llm_api_key_set: bool
    google_api_key_set: bool
    analysis_max_tokens: int
    default_workflow_code: str
    analysis_max_attempts: int
    analysis_retry_delay_seconds: float
    analysis_hold_hours: int
    webhook_timeout_seconds: float
    webhook_max_failures: int
    results_per_pass: int
    no_response_hours: int


class SetAgentsRequest(BaseModel):
    voice_agent_ids: list[str]


class SyncResponse(BaseModel):
    synced: int
    removed: int
    not_read: list[str]  # customer IDs whose voice-engine account gave no answer


class CatalogAgentSummary(BaseModel):
    voice_agent_id: str
    agent_name: str | None
    agent_status: str | None
    voice_account_id: str | None
    is_present: bool
    last_synced_at: datetime | None


class ClientAgentSummary(BaseModel):
    voice_agent_id: str
    enabled: bool
    display_name: str | None
    variable_overrides: dict[str, Any] | None
    agent_name: str | None
    is_present: bool | None


class AgentConfigUpdate(BaseModel):
    display_name: str | None = None
    variable_overrides: dict[str, Any] | None = None


class BatchSummaryAdmin(BaseModel):
    id: uuid.UUID
    voice_batch_id: str | None
    agent_id: str
    status: str
    total_count: int
    scheduled_at: str | None
    created_at: datetime


class PhoneNumberCatalogSummary(BaseModel):
    id: uuid.UUID
    phone_number: str
    telephony_provider: str | None
    rented: bool | None
    renewal_at: str | None
    voice_account_id: str | None
    is_present: bool
    last_synced_at: datetime | None


class ClientPhoneNumberSummary(BaseModel):
    id: uuid.UUID
    phone_number: str
    telephony_provider: str | None
    rented: bool | None
    is_present: bool


class SetPhoneNumbersRequest(BaseModel):
    phone_number_ids: list[uuid.UUID]


class PhoneNumberSyncResponse(BaseModel):
    synced: int
    removed: int
    not_read: list[str]  # customer IDs whose voice-engine account gave no answer
