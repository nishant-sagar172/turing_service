"""Add batches.center_id and calls.patient_id, Kalaam's own ids, returned with every result.

Revision ID: 0021_center_and_patient_ids
Revises: 0020_call_voice_created_at
Create Date: 2026-12-28

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021_center_and_patient_ids"
down_revision = "0020_call_voice_created_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("batches", sa.Column("center_id", postgresql.UUID(as_uuid=True)))
    op.add_column("calls", sa.Column("patient_id", postgresql.UUID(as_uuid=True)))


def downgrade() -> None:
    op.drop_column("calls", "patient_id")
    op.drop_column("batches", "center_id")
