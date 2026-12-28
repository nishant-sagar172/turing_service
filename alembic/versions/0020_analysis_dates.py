"""Add follow-up / appointment dates and not-interested reason to call_analysis

Revision ID: 0020_analysis_dates
Revises: 0019_kalaam_dispositions
Create Date: 2026-12-15

"""

from alembic import op
import sqlalchemy as sa

revision = "0020_analysis_dates"
down_revision = "0019_kalaam_dispositions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("call_analysis", sa.Column("follow_up_date", sa.Date, nullable=True))
    op.add_column(
        "call_analysis", sa.Column("appointment_date", sa.Date, nullable=True)
    )
    op.add_column(
        "call_analysis", sa.Column("appointment_time", sa.String(5), nullable=True)
    )
    op.add_column(
        "call_analysis",
        sa.Column("not_interested_reason", sa.String(40), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("call_analysis", "not_interested_reason")
    op.drop_column("call_analysis", "appointment_time")
    op.drop_column("call_analysis", "appointment_date")
    op.drop_column("call_analysis", "follow_up_date")
