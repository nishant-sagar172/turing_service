"""A client's settings, agents and phone numbers are on its own row.

They came from client_config, client_agent_config and client_phone_numbers. Those stay,
unread, until db_rollout/post_db_cleanup.sh drops them: the version before still runs
while this one is deployed.

Revision ID: 0036_client_settings_on_clients
Revises: 0035_client_master_data
Create Date: 2026-12-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0036_client_settings_on_clients"
down_revision = "0035_client_master_data"
branch_labels = None
depends_on = None

_OPTIONAL = (
    ("default_from_number", sa.String(32)),
    ("settings", postgresql.JSONB()),
    ("google_api_key_enc", sa.Text()),
    ("webhook_url", sa.Text()),
    ("webhook_secret_enc", sa.Text()),
    ("voice_engine_api_key_enc", sa.Text()),
    ("voice_account_id", sa.String(64)),
    ("analysis_llm_api_key_enc", sa.Text()),
)
_WITH_A_START = (
    ("validate_agent_variables", sa.Boolean(), "true"),
    ("voice_engine_timeout_seconds", sa.Float(), "30"),
    ("voice_engine_max_attempts", sa.Integer(), "3"),
    ("voice_engine_retry_delay_seconds", sa.Float(), "0.5"),
    ("call_start_hour", sa.Integer(), "9"),
    ("call_end_hour", sa.Integer(), "20"),
    ("analysis_llm_provider", sa.String(32), "openai"),
    ("analysis_llm_model", sa.String(128), "gpt-5.6-luna"),
    ("analysis_max_tokens", sa.Integer(), "2048"),
    ("default_workflow_code", sa.String(32), "opd"),
    ("analysis_max_attempts", sa.Integer(), "3"),
    ("analysis_retry_delay_seconds", sa.Float(), "1"),
    ("analysis_hold_hours", sa.Integer(), "24"),
    ("webhook_timeout_seconds", sa.Float(), "10"),
    ("webhook_max_failures", sa.Integer(), "3"),
    ("results_per_pass", sa.Integer(), "200"),
    ("no_response_hours", sa.Integer(), "72"),
)
_SETTINGS = [name for name, *_ in (*_OPTIONAL, *_WITH_A_START)]


def upgrade() -> None:
    for name, kind in _OPTIONAL:
        op.add_column("clients", sa.Column(name, kind))
    for name, kind, value in _WITH_A_START:
        op.add_column(
            "clients", sa.Column(name, kind, server_default=value, nullable=False)
        )
    for name, empty in (("agents", "{}"), ("phone_numbers", "[]")):
        op.add_column(
            "clients",
            sa.Column(name, postgresql.JSONB(), server_default=empty, nullable=False),
        )

    copied = ", ".join(f"{name} = coalesce(s.{name}, c.{name})" for name in _SETTINGS)
    op.execute(
        f"UPDATE clients c SET {copied} FROM client_config s WHERE s.client_id = c.id"
    )
    op.execute(
        "UPDATE clients c SET agents = a.agents FROM ("
        " SELECT client_id, jsonb_object_agg(voice_agent_id, jsonb_build_object("
        "'enabled', enabled, 'display_name', display_name,"
        " 'variable_overrides', variable_overrides)) AS agents"
        " FROM client_agent_config GROUP BY client_id) a WHERE a.client_id = c.id"
    )
    op.execute(
        "UPDATE clients c SET phone_numbers = p.numbers FROM ("
        " SELECT u.client_id, jsonb_agg(n.phone_number ORDER BY n.phone_number) AS numbers"
        " FROM client_phone_numbers u JOIN phone_number_catalog n"
        " ON n.id = u.phone_number_id GROUP BY u.client_id) p WHERE p.client_id = c.id"
    )


def downgrade() -> None:
    for name in (*_SETTINGS, "agents", "phone_numbers"):
        op.drop_column("clients", name)
