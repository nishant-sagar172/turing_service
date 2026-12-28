"""Each centre's task types and outcomes, as its Kalaam has them in Setup.

Revision ID: 0023_client_setup_lists
Revises: 0022_customer_settings
Create Date: 2026-12-28

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0023_client_setup_lists"
down_revision = "0022_customer_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_setup_lists",
        sa.Column(
            "client_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("clients.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("center_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("task_types", postgresql.JSONB(), nullable=False),
        sa.Column("outcome_groups", postgresql.JSONB(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("client_setup_lists")
