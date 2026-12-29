"""Every client gets its own voice-engine and AI keys, and the account its agents are in.

Revision ID: 0024_client_keys
Revises: 0023_client_setup_lists
Create Date: 2026-12-28

The values themselves are copied by db_rollout/pre_db_cleanup.sh. The plain
``webhook_secret`` stays for the version still running; post_db_cleanup.sh drops it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0024_client_keys"
down_revision = "0023_client_setup_lists"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("voice_engine_api_key_enc", sa.Text(), None),
    ("voice_engine_timeout_seconds", sa.Float(), "30"),
    ("voice_engine_max_attempts", sa.Integer(), "3"),
    ("voice_engine_retry_delay_seconds", sa.Float(), "0.5"),
    ("voice_account_id", sa.String(64), None),
    ("validate_agent_variables", sa.Boolean(), "true"),
    ("analysis_max_tokens", sa.Integer(), "2048"),
    ("webhook_secret_enc", sa.Text(), None),
)
_CATALOGS = ("agent_catalog", "phone_number_catalog")


def upgrade() -> None:
    for name, kind, value in _COLUMNS:
        op.add_column(
            "client_config",
            sa.Column(name, kind, server_default=value, nullable=value is None),
        )
    for table in _CATALOGS:
        op.add_column(table, sa.Column("voice_account_id", sa.String(64)))


def downgrade() -> None:
    for table in _CATALOGS:
        op.drop_column(table, "voice_account_id")
    for name, _, _ in reversed(_COLUMNS):
        op.drop_column("client_config", name)
