"""Add calls.voice_created_at, the voice engine's own execution timestamp.

It was only available inside raw_payload, which is no longer written.

Revision ID: 0020_call_voice_created_at
Revises: 0019_kalaam_dispositions
Create Date: 2026-12-28

"""

import sqlalchemy as sa
from alembic import op

revision = "0020_call_voice_created_at"
down_revision = "0019_kalaam_dispositions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("voice_created_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("calls", "voice_created_at")
