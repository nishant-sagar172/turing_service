"""How long a client's call or campaign may go without a result; older open ones are closed.

Revision ID: 0034_no_response_hours
Revises: 0033_analysis_agent_optional
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0034_no_response_hours"
down_revision = "0033_analysis_agent_optional"
branch_labels = None
depends_on = None

_FINISHED = (
    "('completed', 'no-answer', 'busy', 'failed', 'canceled', 'cancelled', 'stopped',"
    " 'error', 'balance-low')"
)
_GIVEN_UP = (
    " FROM client_config s WHERE s.client_id = {table}.client_id"
    " AND {table}.created_at < now() - make_interval(days => s.results_lookback_days)"
)


def upgrade() -> None:
    op.add_column(
        "client_config",
        sa.Column(
            "no_response_hours", sa.Integer(), server_default="72", nullable=False
        ),
    )
    # The previous version left these alone from this age on: months-old results are
    # not sent now, and the client is told that the open ones have ended.
    op.execute(
        "UPDATE calls SET notified_at = now()"
        + _GIVEN_UP.format(table="calls")
        + f" AND calls.notified_at IS NULL AND calls.status IN {_FINISHED}"
    )
    op.execute(
        "UPDATE calls SET status = 'failed', hangup_reason = 'no_result_received'"
        + _GIVEN_UP.format(table="calls")
        + f" AND calls.status NOT IN {_FINISHED}"
    )
    op.execute(
        "UPDATE batches SET notified_at = NULL, status ="
        " CASE WHEN scheduled_at IS NULL THEN 'cancelled' ELSE 'failed' END"
        + _GIVEN_UP.format(table="batches")
        + " AND batches.status NOT IN ('completed', 'stopped', 'failed', 'cancelled',"
        " 'canceled', 'deleted')"
        " AND CASE WHEN scheduled_at ~ '^\\d{4}-\\d\\d-\\d\\d[T ]\\d\\d:\\d\\d'"
        " THEN scheduled_at::timestamptz < now() ELSE true END"
    )


def downgrade() -> None:
    op.drop_column("client_config", "no_response_hours")
