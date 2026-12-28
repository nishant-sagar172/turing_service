"""Agent catalog sync + per-client enablement.

Keeps ``agent_catalog`` as a local, queryable mirror of the voice engine's
agent list so client-scoped agent listing never has to call the engine live.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.voice_engine import VoiceEngineClient
from app.db.models import AgentCatalog, ClientAgentConfig

logger = logging.getLogger("turing.agent_sync")


async def sync_catalog(
    session: AsyncSession, client: VoiceEngineClient
) -> dict[str, int]:
    """Refresh ``agent_catalog`` from the voice engine."""
    agents = await client.list_agents()
    snapshots: dict[str, dict[str, Any]] = {}
    for item in agents if isinstance(agents, list) else []:
        if isinstance(item, dict) and item.get("id"):
            item_d = cast(dict[str, Any], item)
            snapshots[str(item_d["id"])] = item_d
    if not snapshots:
        # Taking this as "every agent is gone" would block every client's campaigns.
        logger.warning("Voice engine returned no agents; catalog left as it is")
        return {"synced": 0, "removed": 0}

    now = datetime.now(timezone.utc)
    result = await session.execute(select(AgentCatalog))
    rows = {row.voice_agent_id: row for row in result.scalars().all()}
    for voice_agent_id, snapshot in snapshots.items():
        row = rows.get(voice_agent_id)
        if row is None:
            row = AgentCatalog(voice_agent_id=voice_agent_id)
            session.add(row)
        row.agent_name = snapshot.get("agent_name")
        row.agent_status = snapshot.get("agent_status")
        row.is_present = True

    removed = [
        row
        for voice_agent_id, row in rows.items()
        if row.is_present and voice_agent_id not in snapshots
    ]
    for row in removed:
        row.is_present = False
        row.last_synced_at = now
        logger.warning("Agent removed from voice engine: %s", row.voice_agent_id)

    # Only real changes are saved row by row; the sync time is one statement.
    await session.flush()
    await session.execute(
        update(AgentCatalog)
        .where(AgentCatalog.is_present.is_(True))
        .values(last_synced_at=now)
        .execution_options(synchronize_session=False)
    )
    return {"synced": len(snapshots), "removed": len(removed)}


async def list_client_agents(
    session: AsyncSession, client_id: uuid.UUID
) -> list[tuple[ClientAgentConfig, AgentCatalog]]:
    """A client's enabled + still-present agents, catalog joined in."""
    result = await session.execute(
        select(ClientAgentConfig, AgentCatalog)
        .join(
            AgentCatalog,
            ClientAgentConfig.voice_agent_id == AgentCatalog.voice_agent_id,
        )
        .where(
            ClientAgentConfig.client_id == client_id,
            ClientAgentConfig.enabled.is_(True),
            AgentCatalog.is_present.is_(True),
        )
    )
    return [(config, catalog) for config, catalog in result.all()]


async def is_agent_enabled(
    session: AsyncSession, client_id: uuid.UUID, voice_agent_id: str
) -> bool:
    result = await session.execute(
        select(ClientAgentConfig.enabled)
        .join(
            AgentCatalog,
            ClientAgentConfig.voice_agent_id == AgentCatalog.voice_agent_id,
        )
        .where(
            ClientAgentConfig.client_id == client_id,
            ClientAgentConfig.voice_agent_id == voice_agent_id,
            ClientAgentConfig.enabled.is_(True),
            AgentCatalog.is_present.is_(True),
        )
    )
    return result.scalar_one_or_none() is True


async def set_client_agents(
    session: AsyncSession,
    client_id: uuid.UUID,
    voice_agent_ids: list[str],
) -> None:
    """Bulk-set a client's enabled agent ids (admin action) — replaces the set."""
    result = await session.execute(
        select(ClientAgentConfig).where(ClientAgentConfig.client_id == client_id)
    )
    existing = {row.voice_agent_id: row for row in result.scalars().all()}
    wanted = set(voice_agent_ids)

    for voice_agent_id, row in existing.items():
        row.enabled = voice_agent_id in wanted

    for voice_agent_id in wanted - existing.keys():
        session.add(
            ClientAgentConfig(
                client_id=client_id,
                voice_agent_id=voice_agent_id,
                enabled=True,
            )
        )


async def get_variable_overrides(
    session: AsyncSession, client_id: uuid.UUID, voice_agent_id: str
) -> dict[str, Any]:
    result = await session.execute(
        select(ClientAgentConfig.variable_overrides).where(
            ClientAgentConfig.client_id == client_id,
            ClientAgentConfig.voice_agent_id == voice_agent_id,
        )
    )
    overrides = result.scalar_one_or_none()
    return overrides if isinstance(overrides, dict) else {}


async def list_catalog(
    session: AsyncSession, *, include_missing: bool = True
) -> list[AgentCatalog]:
    """Full agent catalog for the admin surface — not filtered by client."""
    stmt = select(AgentCatalog).order_by(AgentCatalog.agent_name)
    if not include_missing:
        stmt = stmt.where(AgentCatalog.is_present.is_(True))
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def list_client_agent_config(
    session: AsyncSession,
    client_id: uuid.UUID,
) -> list[tuple[ClientAgentConfig, AgentCatalog | None]]:
    """All ClientAgentConfig rows for a client, LEFT-joined to the catalog.

    Returns drifted (catalog-missing) agents too so the admin can see and
    explicitly handle them rather than having them silently disappear.
    """
    result = await session.execute(
        select(ClientAgentConfig, AgentCatalog)
        .outerjoin(
            AgentCatalog,
            ClientAgentConfig.voice_agent_id == AgentCatalog.voice_agent_id,
        )
        .where(ClientAgentConfig.client_id == client_id)
        .order_by(AgentCatalog.agent_name)
    )
    return [(cfg, cat) for cfg, cat in result.all()]


async def unknown_agent_ids(
    session: AsyncSession, voice_agent_ids: list[str]
) -> list[str]:
    """Return which ids in ``voice_agent_ids`` are absent or missing from the catalog."""
    if not voice_agent_ids:
        return []
    result = await session.execute(
        select(AgentCatalog.voice_agent_id).where(
            AgentCatalog.voice_agent_id.in_(voice_agent_ids),
            AgentCatalog.is_present.is_(True),
        )
    )
    known = {row for (row,) in result.all()}
    return [aid for aid in voice_agent_ids if aid not in known]


async def update_client_agent_config(
    session: AsyncSession,
    client_id: uuid.UUID,
    voice_agent_id: str,
    *,
    display_name: str | None = None,
    variable_overrides: dict[str, Any] | None = None,
) -> ClientAgentConfig:
    """Upsert per-agent display_name / variable_overrides for one client."""
    result = await session.execute(
        select(ClientAgentConfig).where(
            ClientAgentConfig.client_id == client_id,
            ClientAgentConfig.voice_agent_id == voice_agent_id,
        )
    )
    cfg = result.scalar_one_or_none()
    if cfg is None:
        cfg = ClientAgentConfig(
            client_id=client_id, voice_agent_id=voice_agent_id, enabled=False
        )
        session.add(cfg)
    if display_name is not None:
        cfg.display_name = display_name
    if variable_overrides is not None:
        cfg.variable_overrides = variable_overrides
    await session.flush()
    return cfg
