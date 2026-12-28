"""Locks shared by every worker, held in Postgres and freed when a process dies."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

_TRY_LOCK = text("SELECT pg_try_advisory_lock(hashtextextended(:name, 0))")
_UNLOCK = text("SELECT pg_advisory_unlock(hashtextextended(:name, 0))")

# One connection per process holds all its locks; Postgres ties them to it.
_connection: AsyncConnection | None = None
_connection_guard = asyncio.Lock()
_held: set[str] = set()


async def _run(statement: object, name: str) -> bool:
    global _connection
    from app.db.session import get_engine

    async with _connection_guard:
        for attempt in range(2):
            try:
                if _connection is None:
                    connection = await get_engine().connect()
                    _connection = await connection.execution_options(
                        isolation_level="AUTOCOMMIT"
                    )
                result = await _connection.execute(statement, {"name": name})  # type: ignore[call-overload]
                return bool(result.scalar_one())
            except DBAPIError:
                await _drop_connection()
                if attempt:
                    raise
    return False


async def _drop_connection() -> None:
    global _connection
    connection, _connection = _connection, None
    if connection is not None:
        await connection.invalidate()
        await connection.close()


@asynccontextmanager
async def try_lock(name: str) -> AsyncIterator[bool]:
    """Yield whether this task got the lock; never waits for another holder."""
    # Postgres lets one connection take the same lock twice, so check here first.
    if name in _held:
        yield False
        return
    _held.add(name)
    try:
        if not await _run(_TRY_LOCK, name):
            yield False
            return
        try:
            yield True
        finally:
            await _run(_UNLOCK, name)
    finally:
        _held.discard(name)


async def is_leader(name: str) -> bool:
    """True in the one worker that keeps ``name`` until its process ends."""
    return await _run(_TRY_LOCK, name)


async def close() -> None:
    async with _connection_guard:
        await _drop_connection()
