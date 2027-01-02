"""What a call came to in the centre's own lists.

Revision ID: 0037_call_analysis_setup_choice
Revises: 0036_client_settings_on_clients
Create Date: 2027-01-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0037_call_analysis_setup_choice"
down_revision = "0036_client_settings_on_clients"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("call_analysis", sa.Column("setup_choice", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("call_analysis", "setup_choice")
