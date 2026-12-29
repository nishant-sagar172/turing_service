"""When each call ended, so "tomorrow" in it is counted from the right day.

Revision ID: 0031_call_ended_at
Revises: 0030_client_google_key
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0031_call_ended_at"
down_revision = "0030_client_google_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("ended_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("calls", "ended_at")
