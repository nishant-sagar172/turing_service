"""New analyses no longer repeat their call's agent; the post script drops the column.

Revision ID: 0033_analysis_agent_optional
Revises: 0032_calling_hours
Create Date: 2026-12-29
"""

from alembic import op

revision = "0033_analysis_agent_optional"
down_revision = "0032_calling_hours"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("call_analysis", "agent_id", nullable=True)


def downgrade() -> None:
    op.execute(
        "UPDATE call_analysis SET agent_id = calls.agent_id "
        "FROM calls WHERE calls.id = call_analysis.call_id"
    )
    op.alter_column("call_analysis", "agent_id", nullable=False)
