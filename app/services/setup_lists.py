"""Saving what each centre has in Kalaam's Setup, as its Kalaam sends it. Read it from
memory: client_settings.center_setup."""

from __future__ import annotations

import uuid

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ClientSetupLists
from app.schemas.setup_lists import SetupListsUpdate
from app.services import client_settings


async def save_setup_lists(
    session: AsyncSession,
    client_id: uuid.UUID,
    center_id: uuid.UUID,
    lists: SetupListsUpdate,
) -> bool:
    """Replace the centre's lists in one statement; False if newer ones are here."""
    values = lists.model_dump()
    statement = (
        insert(ClientSetupLists)
        .values(client_id=client_id, center_id=center_id, **values)
        .on_conflict_do_update(
            index_elements=["client_id", "center_id"],
            set_={**values, "updated_at": func.now()},
            where=ClientSetupLists.read_at < lists.read_at,
        )
        .returning(ClientSetupLists.client_id)
    )
    saved = (await session.execute(statement)).scalar_one_or_none() is not None
    await session.commit()
    if saved:
        await client_settings.refresh()
    return saved
