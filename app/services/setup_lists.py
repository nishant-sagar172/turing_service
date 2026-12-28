"""Keeping each centre's task types and outcomes as its Kalaam sends them."""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ClientSetupLists
from app.schemas.setup_lists import SetupListsUpdate


async def save_setup_lists(
    session: AsyncSession,
    client_id: uuid.UUID,
    center_id: uuid.UUID,
    lists: SetupListsUpdate,
) -> bool:
    """Replace the centre's lists in one statement; False if newer ones are here."""
    values = {
        "task_types": [t.model_dump() for t in lists.task_types],
        "outcome_groups": [g.model_dump() for g in lists.outcome_groups],
        "read_at": lists.read_at,
    }
    statement = (
        insert(ClientSetupLists)
        .values(client_id=client_id, center_id=center_id, **values)
        .on_conflict_do_update(
            index_elements=["client_id", "center_id"],
            set_=values,
            where=ClientSetupLists.read_at < lists.read_at,
        )
        .returning(ClientSetupLists.client_id)
    )
    saved = (await session.execute(statement)).scalar_one_or_none() is not None
    await session.commit()
    return saved
