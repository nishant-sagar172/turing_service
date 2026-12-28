"""Add the refined transcript to calls

Revision ID: 0023_calls_refined_transcript
Revises: 0022_analysis_care_loops
Create Date: 2026-12-29

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0023_calls_refined_transcript"
down_revision = "0022_analysis_care_loops"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("refined_transcript", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("calls", "refined_transcript")
