"""Each client's calling hours, and the hours each agent has on the voice engine.

Revision ID: 0032_calling_hours
Revises: 0031_call_ended_at
Create Date: 2026-12-29

db_rollout/pre_db_cleanup.sh keeps the hours a client's agents already have.
"""

import sqlalchemy as sa
from alembic import op

revision = "0032_calling_hours"
down_revision = "0031_call_ended_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name, value in (("call_start_hour", "9"), ("call_end_hour", "20")):
        op.add_column(
            "client_config",
            sa.Column(name, sa.Integer(), server_default=value, nullable=False),
        )
        op.add_column("agent_catalog", sa.Column(name, sa.Integer()))


def downgrade() -> None:
    for name in ("call_end_hour", "call_start_hour"):
        op.drop_column("agent_catalog", name)
        op.drop_column("client_config", name)
