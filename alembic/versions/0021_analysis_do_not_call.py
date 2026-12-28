"""Add do_not_call flag to call_analysis

Revision ID: 0021_analysis_do_not_call
Revises: 0020_analysis_dates
Create Date: 2026-12-16

"""

from alembic import op
import sqlalchemy as sa

revision = "0021_analysis_do_not_call"
down_revision = "0020_analysis_dates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("call_analysis", sa.Column("do_not_call", sa.Boolean, nullable=True))


def downgrade() -> None:
    op.drop_column("call_analysis", "do_not_call")
