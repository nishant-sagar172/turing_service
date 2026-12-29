"""Each centre's pathways, WhatsApp escalation types, and its hospital's and own details, beside its setup lists.

Revision ID: 0029_center_setup_details
Revises: 0028_client_keys
Create Date: 2026-12-29

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0029_center_setup_details"
down_revision = "0028_client_keys"
branch_labels = None
depends_on = None

_DETAILS = ("hospital", "center", "pathways", "escalation_types")


def upgrade() -> None:
    for name in _DETAILS:
        op.add_column("client_setup_lists", sa.Column(name, postgresql.JSONB()))
    op.add_column(
        "client_setup_lists",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    for name in ("updated_at", *reversed(_DETAILS)):
        op.drop_column("client_setup_lists", name)
