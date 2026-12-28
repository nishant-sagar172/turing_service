"""The Kalaam ids every request and result carries."""

from __future__ import annotations

import uuid
from typing import Any

# A recipient's patient in Kalaam. Not "patient_id": prompts use that as a variable.
PATIENT_ID_FIELD = "kalaam_patient_id"
# Recipient fields that identify the call and are never part of what the agent says.
LINK_FIELDS = frozenset({PATIENT_ID_FIELD, "client_ref", "patient_uhid"})


def parse_id(raw: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None
