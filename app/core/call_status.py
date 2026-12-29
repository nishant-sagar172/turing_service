"""Single source of truth for call-status vocabulary."""

from __future__ import annotations

CONNECTED_STATUSES: frozenset[str] = frozenset({"completed"})
NOT_CONNECTED_STATUSES: frozenset[str] = frozenset(
    {
        "no-answer",
        "busy",
        "failed",
        "canceled",
        "cancelled",
        "stopped",
        "error",
        "balance-low",
    }
)
TERMINAL_STATUSES: frozenset[str] = CONNECTED_STATUSES | NOT_CONNECTED_STATUSES

# Campaigns get one webhook with the batch's own status and no execution id; one
# of these is the only signal that the batch's calls are ready to pull.
BATCH_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"completed", "stopped", "failed", "cancelled", "canceled"}
)
# Its calls not dialled by then never will be.
BATCH_ENDED_EARLY_STATUSES: frozenset[str] = (
    BATCH_TERMINAL_STATUSES - CONNECTED_STATUSES
) | {"deleted"}
BATCH_ENDED_STATUSES: frozenset[str] = BATCH_ENDED_EARLY_STATUSES | CONNECTED_STATUSES

# The hangup reason of a call closed because the voice engine never gave its result.
NO_RESULT_REASON = "no_result_received"


def normalize_batch_status(raw: str | None) -> str | None:
    """Reduce the voice engine's batch state to a bare status token.

    Bolna reports a scheduled batch as ``"scheduled at 2026-09-15T14:16:00+00:00"``
    — a status with the timestamp glued on. Stored verbatim that value never
    equals ``"scheduled"``, so anything filtering on status silently skips the
    batch. Only the leading token is kept; the schedule itself already lives in
    ``Batch.scheduled_at``.
    """
    if raw is None:
        return None
    return raw.split(" at ", 1)[0].strip() or None
