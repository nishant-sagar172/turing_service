"""Each kind of a centre's master data has its own row.

Revision ID: 0035_client_master_data
Revises: 0034_no_response_hours
Create Date: 2026-12-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0035_client_master_data"
down_revision = "0034_no_response_hours"
branch_labels = None
depends_on = None


def _center_table(name: str, *columns: sa.Column) -> None:
    op.create_table(
        name,
        sa.Column(
            "client_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("clients.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("center_id", postgresql.UUID(as_uuid=True), primary_key=True),
        *columns,
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def upgrade() -> None:
    # Kalaam sends all of it again: nothing is carried over.
    op.drop_table("client_setup_lists")
    _center_table(
        "client_master_data",
        sa.Column("kind", sa.Text(), primary_key=True),
        sa.Column("data", postgresql.JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("client_master_data")
    jsonb = postgresql.JSONB()
    _center_table(
        "client_setup_lists",
        sa.Column("task_types", jsonb, nullable=False),
        sa.Column("outcome_groups", jsonb, nullable=False),
        *(
            sa.Column(name, jsonb)
            for name in ("hospital", "center", "pathways", "escalation_types")
        ),
    )
