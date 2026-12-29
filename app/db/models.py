"""turing's own persistence: clients (tenants), agent catalog, batches, calls.

turing is the source of truth for full call records (transcripts, cost).
Every domain row is scoped to a ``client_id`` (tenant); the voice engine
(currently Bolna) is referenced by its own ids, stored as ``voice_*`` columns.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Client(TimestampMixin, Base):
    """A tenant: one registered consumer of this service."""

    __tablename__ = "clients"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    api_keys: Mapped[list[ClientApiKey]] = relationship(
        back_populates="client", cascade="all, delete-orphan"
    )
    config: Mapped[ClientConfig | None] = relationship(
        back_populates="client", cascade="all, delete-orphan", uselist=False
    )
    agent_configs: Mapped[list[ClientAgentConfig]] = relationship(
        back_populates="client", cascade="all, delete-orphan"
    )
    phone_numbers: Mapped[list[ClientPhoneNumber]] = relationship(
        back_populates="client", cascade="all, delete-orphan"
    )


class ClientApiKey(TimestampMixin, Base):
    """A hashed API key credential belonging to a client. Plaintext shown once."""

    __tablename__ = "client_api_keys"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    label: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    client: Mapped[Client] = relationship(back_populates="api_keys")


class ClientConfig(TimestampMixin, Base):
    """One client's settings. Every client has a row; the values it starts with are
    the column defaults. What concerns the whole server is in app/config.py."""

    __tablename__ = "client_config"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    default_from_number: Mapped[str | None] = mapped_column(String(32))
    # What the client chose for itself: transcript_language.
    settings: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Refines its transcripts, when it chose a language.
    google_api_key_enc: Mapped[str | None] = mapped_column(Text)
    webhook_url: Mapped[str | None] = mapped_column(Text)
    webhook_secret_enc: Mapped[str | None] = mapped_column(Text)
    # Refuse a call or campaign that lacks a variable the agent's prompt needs.
    validate_agent_variables: Mapped[bool] = mapped_column(
        Boolean, server_default="true", nullable=False
    )

    # Its voice-engine (Bolna) account. The ID is what the last sync read with the key.
    voice_engine_api_key_enc: Mapped[str | None] = mapped_column(Text)
    voice_account_id: Mapped[str | None] = mapped_column(String(64))
    voice_engine_timeout_seconds: Mapped[float] = mapped_column(
        Float, server_default="30", nullable=False
    )
    # Tries of a read; the wait before the second doubles after each.
    voice_engine_max_attempts: Mapped[int] = mapped_column(
        Integer, server_default="3", nullable=False
    )
    voice_engine_retry_delay_seconds: Mapped[float] = mapped_column(
        Float, server_default="0.5", nullable=False
    )
    # Hours of the day, in the patient's time zone: calls from the start until the end.
    call_start_hour: Mapped[int] = mapped_column(
        Integer, server_default="9", nullable=False
    )
    call_end_hour: Mapped[int] = mapped_column(
        Integer, server_default="20", nullable=False
    )

    # The AI that reads finished calls.
    analysis_llm_provider: Mapped[str] = mapped_column(
        String(32), server_default="openai", nullable=False
    )
    analysis_llm_model: Mapped[str] = mapped_column(
        String(128), server_default="gpt-5.6-luna", nullable=False
    )
    analysis_llm_api_key_enc: Mapped[str | None] = mapped_column(Text)
    # The longest answer allowed; a truncated one leaves the call without an outcome.
    analysis_max_tokens: Mapped[int] = mapped_column(
        Integer, server_default="2048", nullable=False
    )
    default_workflow_code: Mapped[str] = mapped_column(
        String(32), server_default="opd", nullable=False
    )
    analysis_max_attempts: Mapped[int] = mapped_column(
        Integer, server_default="3", nullable=False
    )
    # Doubles after each attempt.
    analysis_retry_delay_seconds: Mapped[float] = mapped_column(
        Float, server_default="1", nullable=False
    )
    # While the AI is down a result is held this long, then goes without an analysis.
    analysis_hold_hours: Mapped[int] = mapped_column(
        Integer, server_default="24", nullable=False
    )
    webhook_timeout_seconds: Mapped[float] = mapped_column(
        Float, server_default="10", nullable=False
    )
    # Failures in a row after which the client is left until the next pass.
    webhook_max_failures: Mapped[int] = mapped_column(
        Integer, server_default="3", nullable=False
    )
    # Unsent results retried in one pass, and how old a call may be to be retried.
    results_per_pass: Mapped[int] = mapped_column(
        Integer, server_default="200", nullable=False
    )
    results_lookback_days: Mapped[int] = mapped_column(
        Integer, server_default="7", nullable=False
    )

    client: Mapped[Client] = relationship(back_populates="config")


class ClientSetupLists(Base):
    """What one centre has in Kalaam's Setup, as its Kalaam last sent it."""

    __tablename__ = "client_setup_lists"

    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="CASCADE"),
        primary_key=True,
    )
    center_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    # Empty only in a row saved before Kalaam sent them (escalation_types too).
    hospital: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    center: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pathways: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    task_types: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    outcome_groups: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    escalation_types: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # When Kalaam read them; an older reading never replaces a newer one.
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # When it was saved here: how the other workers notice (client_settings.py).
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentCatalog(TimestampMixin, Base):
    """turing's cached view of an agent on the voice engine."""

    __tablename__ = "agent_catalog"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    voice_agent_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    voice_account_id: Mapped[str | None] = mapped_column(String(64))
    agent_name: Mapped[str | None] = mapped_column(String(256))
    agent_status: Mapped[str | None] = mapped_column(String(32))
    # Its calling hours on the voice engine, as last read or set.
    call_start_hour: Mapped[int | None] = mapped_column(Integer)
    call_end_hour: Mapped[int | None] = mapped_column(Integer)
    is_present: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ClientAgentConfig(TimestampMixin, Base):
    """Per-client enablement + overrides for a catalog agent."""

    __tablename__ = "client_agent_config"
    __table_args__ = (
        UniqueConstraint("client_id", "voice_agent_id", name="uq_client_agent"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    voice_agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(256))
    variable_overrides: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    client: Mapped[Client] = relationship(back_populates="agent_configs")


class PhoneNumberCatalog(TimestampMixin, Base):
    """Turing's cached view of phone numbers on the voice engine account."""

    __tablename__ = "phone_number_catalog"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    phone_number: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    voice_account_id: Mapped[str | None] = mapped_column(String(64))
    telephony_provider: Mapped[str | None] = mapped_column(String(64))
    rented: Mapped[bool | None] = mapped_column(Boolean)
    renewal_at: Mapped[str | None] = mapped_column(String(64))
    is_present: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    client_assignments: Mapped[list[ClientPhoneNumber]] = relationship(
        back_populates="phone_number_catalog", cascade="all, delete-orphan"
    )


class ClientPhoneNumber(TimestampMixin, Base):
    """Assignment of a catalog phone number to a client (tenant)."""

    __tablename__ = "client_phone_numbers"
    __table_args__ = (
        UniqueConstraint("client_id", "phone_number_id", name="uq_client_phone_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    phone_number_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("phone_number_catalog.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    client: Mapped[Client] = relationship(back_populates="phone_numbers")
    phone_number_catalog: Mapped[PhoneNumberCatalog] = relationship(
        back_populates="client_assignments"
    )


class Batch(TimestampMixin, Base):
    """A campaign submitted by a client (maps 1:1 to a voice-engine batch)."""

    __tablename__ = "batches"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id"),
        nullable=False,
        index=True,
    )
    # Kalaam's centre the campaign was started in.
    center_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    from_number: Mapped[str | None] = mapped_column(String(32))
    voice_batch_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(128), default="created", nullable=False)
    total_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    valid_count: Mapped[int | None] = mapped_column(Integer)
    scheduled_at: Mapped[str | None] = mapped_column(String(64))
    workflow_code: Mapped[str | None] = mapped_column(String(32))
    # NULL means the client hasn't been notified of the current status yet.
    notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )

    calls: Mapped[list[Call]] = relationship(back_populates="batch")

    __table_args__ = (
        UniqueConstraint(
            "client_id", "voice_batch_id", name="uq_batch_client_voice_id"
        ),
    )


class Call(TimestampMixin, Base):
    """One outbound call (a voice-engine execution) — single sends and batch members."""

    __tablename__ = "calls"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id"),
        nullable=False,
        index=True,
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batches.id"), index=True
    )
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    contact_number: Mapped[str | None] = mapped_column(String(32))
    # Single calls only; batch calls read these from their batch.
    from_number: Mapped[str | None] = mapped_column(String(32))
    workflow_code: Mapped[str | None] = mapped_column(String(32))
    # Kalaam's patient; NULL when the number called is linked to nobody there.
    patient_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    patient_ref: Mapped[str | None] = mapped_column(String(128))
    # The client's own row id, echoed back so they can match an outcome to
    # the record they sent without relying on phone or patient_ref.
    client_ref: Mapped[str | None] = mapped_column(String(128))
    voice_call_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    transcript: Mapped[str | None] = mapped_column(Text)
    refined_transcript: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    recording_url: Mapped[str | None] = mapped_column(Text)
    extracted_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    cost: Mapped[float | None] = mapped_column(Float)
    duration: Mapped[float | None] = mapped_column(Float)
    hangup_reason: Mapped[str | None] = mapped_column(String(128))
    retry_count: Mapped[int | None] = mapped_column(Integer)
    # The voice engine's own execution time; created_at is when turing saved the row.
    voice_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the voice engine reported it finished. Dates said in the call count from
    # it: retries move updated_at, and voice_created_at is when the call was queued.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set once the terminal outcome has been delivered to the client (or there
    # was nothing to deliver). NULL means "still owes a client notification":
    # completion claims the row with a conditional UPDATE so the outcome is
    # forwarded exactly once, and the recovery pass re-picks any NULL terminal
    # row left behind by a crash or a failed delivery.
    notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )

    batch: Mapped[Batch | None] = relationship(back_populates="calls")
    analysis: Mapped[CallAnalysis | None] = relationship(
        back_populates="call", uselist=False, cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("client_id", "voice_call_id", name="uq_call_client_voice_id"),
        # Serves the tenant + date-range predicate every analytics query applies,
        # and the date_trunc grouping in the timeseries endpoint.
        Index("ix_calls_client_created", "client_id", "created_at"),
    )


class CallAnalysis(TimestampMixin, Base):
    """LLM-generated outcome classification for a completed call."""

    __tablename__ = "call_analysis"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("calls.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batches.id", ondelete="SET NULL"), index=True
    )
    call_outcome: Mapped[str | None] = mapped_column(String(64), index=True)
    disposition_status: Mapped[str | None] = mapped_column(String(64), index=True)
    sub_status: Mapped[str | None] = mapped_column(String(64))
    # Mirrors Kalaam's workflows.workflow_code — not a Kalaam "task type".
    workflow_code: Mapped[str | None] = mapped_column(String(32))
    summary: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    requests: Mapped[list[str] | None] = mapped_column(JSONB)
    urgency: Mapped[str | None] = mapped_column(String(16), index=True)
    confidence: Mapped[float | None] = mapped_column(Float)
    symptoms_reported: Mapped[list[str] | None] = mapped_column(JSONB)
    follow_up_date: Mapped[date | None] = mapped_column(Date)
    appointment_date: Mapped[date | None] = mapped_column(Date)
    appointment_time: Mapped[str | None] = mapped_column(String(5))
    not_interested_reason: Mapped[str | None] = mapped_column(String(40))
    do_not_call: Mapped[bool | None] = mapped_column(Boolean)
    callback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    preferred_appointment_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    preferred_doctor: Mapped[str | None] = mapped_column(String(120))
    reschedule_requested: Mapped[bool | None] = mapped_column(Boolean)
    reschedule_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deceased_reported: Mapped[bool | None] = mapped_column(Boolean)
    estimate_amount: Mapped[float | None] = mapped_column(Float)
    model_used: Mapped[str | None] = mapped_column(String(128))
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    call: Mapped[Call] = relationship(back_populates="analysis")
