"""Add callback, preferred-appointment, reschedule, deceased and estimate columns

Revision ID: 0022_analysis_care_loops
Revises: 0021_analysis_do_not_call
Create Date: 2026-12-16

"""

from alembic import op
import sqlalchemy as sa

revision = "0022_analysis_care_loops"
down_revision = "0021_analysis_do_not_call"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("callback_at", sa.DateTime(timezone=True)),
    ("preferred_appointment_at", sa.DateTime(timezone=True)),
    ("preferred_doctor", sa.String(120)),
    ("reschedule_requested", sa.Boolean()),
    ("reschedule_to", sa.DateTime(timezone=True)),
    ("deceased_reported", sa.Boolean()),
    ("estimate_amount", sa.Float()),
)


def upgrade() -> None:
    for name, column_type in _COLUMNS:
        op.add_column("call_analysis", sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("call_analysis", name)
