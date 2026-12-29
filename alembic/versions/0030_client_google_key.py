"""Every client gets its own Google key, for refined transcripts.

Revision ID: 0030_client_google_key
Revises: 0029_center_setup_details
Create Date: 2026-12-29

The value itself is copied by db_rollout/pre_db_cleanup.sh.
"""

import sqlalchemy as sa
from alembic import op

revision = "0030_client_google_key"
down_revision = "0029_center_setup_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("client_config", sa.Column("google_api_key_enc", sa.Text()))


def downgrade() -> None:
    op.drop_column("client_config", "google_api_key_enc")
