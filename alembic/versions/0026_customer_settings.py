"""Every client gets its own settings: the AI that reads its calls, retries, limits and time limits.

Revision ID: 0026_customer_settings
Revises: 0025_center_and_patient_ids
Create Date: 2026-12-28

"""

import os

import sqlalchemy as sa
from alembic import op

revision = "0026_customer_settings"
down_revision = "0025_center_and_patient_ids"
branch_labels = None
depends_on = None

_LIMITS = (
    ("analysis_max_attempts", sa.Integer(), "3"),
    ("analysis_retry_delay_seconds", sa.Float(), "1"),
    ("analysis_hold_hours", sa.Integer(), "24"),
    ("webhook_timeout_seconds", sa.Float(), "10"),
    ("webhook_max_failures", sa.Integer(), "3"),
    ("results_per_pass", sa.Integer(), "200"),
    ("results_lookback_days", sa.Integer(), "7"),
)
_NEW_CLIENT = {
    "analysis_llm_provider": "openai",
    "analysis_llm_model": "gpt-5.6-luna",
    "default_workflow_code": "opd",
}


def upgrade() -> None:
    for name, kind, value in _LIMITS:
        op.add_column(
            "client_config",
            sa.Column(name, kind, server_default=value, nullable=False),
        )
    for name, value in _NEW_CLIENT.items():
        op.alter_column("client_config", name, server_default=value)

    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO client_config (id, client_id, analysis_llm_provider,"
            " analysis_llm_model, default_workflow_code)"
            " SELECT gen_random_uuid(), id, NULL, NULL, NULL FROM clients"
            " ON CONFLICT (client_id) DO NOTHING"
        )
    )
    # What the previous version used for a client that had not set its own: the server's
    # model when the pre script passes it, else the default.
    bind.execute(
        sa.text(
            "UPDATE client_config SET"
            " default_workflow_code = coalesce(nullif(default_workflow_code, ''), 'opd'),"
            " analysis_llm_provider ="
            "  coalesce(nullif(analysis_llm_provider, ''), :provider),"
            " analysis_llm_model = coalesce(nullif(analysis_llm_model, ''), :model,"
            "  CASE coalesce(nullif(analysis_llm_provider, ''), :provider)"
            "  WHEN 'anthropic' THEN 'claude-haiku-4-5-20251001'"
            "  ELSE 'gpt-5.6-luna' END)"
        ).bindparams(
            sa.bindparam(
                "provider", os.environ.get("LLM_PROVIDER") or "openai", sa.String()
            ),
            sa.bindparam("model", os.environ.get("LLM_MODEL") or None, sa.String()),
        )
    )


def downgrade() -> None:
    for name in _NEW_CLIENT:
        op.alter_column("client_config", name, server_default=None)
    for name, _, _ in reversed(_LIMITS):
        op.drop_column("client_config", name)
