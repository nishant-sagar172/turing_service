"""Saving each centre's master data, one row a kind. Read it from memory:
client_settings.master_data. Another kind needs only its schema and its endpoint."""

from __future__ import annotations

import uuid

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ClientMasterData
from app.schemas.master_data import MasterDataUpdate
from app.services import client_settings


async def save_master_data(
    session: AsyncSession,
    client_id: uuid.UUID,
    center_id: uuid.UUID,
    kind: client_settings.MasterDataKind,
    update: MasterDataUpdate,
) -> bool:
    """Replace the centre's data of this kind; False if newer data is here."""
    data = update.model_dump(exclude={"read_at"})
    values = {"data": data.get("items", data), "read_at": update.read_at}
    statement = (
        insert(ClientMasterData)
        .values(client_id=client_id, center_id=center_id, kind=kind, **values)
        .on_conflict_do_update(
            index_elements=["client_id", "center_id", "kind"],
            set_={**values, "updated_at": func.now()},
            where=ClientMasterData.read_at < update.read_at,
        )
        .returning(ClientMasterData.client_id)
    )
    saved = (await session.execute(statement)).scalar_one_or_none() is not None
    await session.commit()
    if saved:
        await client_settings.refresh()
    return saved
