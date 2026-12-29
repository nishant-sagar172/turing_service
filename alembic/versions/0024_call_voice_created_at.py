"""Add calls.voice_created_at, the voice engine's own execution timestamp.

It was only available inside raw_payload, which is no longer written.

Revision ID: 0024_call_voice_created_at
Revises: 0023_calls_refined_transcript
Create Date: 2026-12-28

"""

import sqlalchemy as sa
from alembic import op

revision = "0024_call_voice_created_at"
down_revision = "0023_calls_refined_transcript"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("voice_created_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("calls", "voice_created_at")
