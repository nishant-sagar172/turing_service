"""FastAPI application entrypoint for turing_service.

API layout:
- ``/health``, ``/health/ready``  — open (liveness/readiness)
- ``/v1/admin/*``                 — X-Admin-Key (operator surface)
- ``/v1/me``                      — X-API-Key (the client's own record)
- ``/v1/*``                       — business surface, X-API-Key (tenant-scoped)
- ``/webhooks/voice``             — voice-engine callbacks, IP-allowlist auth

Every response carries ``X-Request-ID``; every error uses the standard
envelope ``{error, message, detail, request_id}`` (see app/errors.py).
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import __version__
from app.config import get_settings
from app.db.locks import is_leader
from app.db.session import dispose_engine, get_session_factory
from app.errors import register_error_handlers
from app.middleware import AuthMiddleware, RequestContextMiddleware
from app.routers import (
    admin,
    agents,
    analytics,
    batches,
    calls,
    dates,
    health,
    master_data,
    me,
    phone_numbers,
    workflows,
    webhooks,
)
from app.services import client_settings
from app.services.agent_sync import sync_catalog
from app.services.batch_follow_up import follow_up_open_batches
from app.services.call_sync import (
    recover_unnotified_batches,
    recover_unnotified_calls,
    sync_open_single_calls,
)
from app.services.refined_transcript import recover_refined_transcripts
from app.services.voice_engines import VoiceEngines

logger = logging.getLogger("turing_service")

# Held by one worker, so the regular checks run once however many there are.
_BACKGROUND_LOCK = "background-checks"


async def _sync_loop(app: FastAPI, interval_minutes: float) -> None:
    interval = interval_minutes * 60
    while True:
        await asyncio.sleep(interval)
        try:
            if not await is_leader(_BACKGROUND_LOCK):
                continue
            async with get_session_factory()() as session:
                result = await sync_catalog(session, app.state.voice_engines)
                await session.commit()
                logger.info("Agent catalog sync: %s", result)
        except Exception:
            logger.exception("Agent catalog sync failed")


async def _single_call_sync_loop(app: FastAPI, interval_minutes: float) -> None:
    interval = interval_minutes * 60
    while True:
        await asyncio.sleep(interval)
        try:
            if not await is_leader(_BACKGROUND_LOCK):
                continue
            settings = get_settings()
            async with get_session_factory()() as session:
                finished = await sync_open_single_calls(
                    session, app.state.voice_engines, settings
                )
            open_batches = await follow_up_open_batches(
                app.state.voice_engines, settings
            )
            # Separate session: durable backstop for terminal calls (single AND
            # batch) whose completion was lost to a restart or a failed delivery.
            async with get_session_factory()() as session:
                recovered = await recover_unnotified_calls(session, settings)
            async with get_session_factory()() as session:
                batches_recovered = await recover_unnotified_batches(session, settings)
            async with get_session_factory()() as session:
                transcripts_scheduled = await recover_refined_transcripts(session)
            logger.info(
                "Single call sync: %d finished, %d open batches followed up, "
                "%d recovered, %d batches recovered, %d transcripts scheduled",
                finished,
                open_batches,
                recovered,
                batches_recovered,
                transcripts_scheduled,
            )
        except Exception:
            logger.exception("Single call sync failed")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level.upper())
    logger.info(
        "Starting %s (env=%s) -> voice engine %s | DB %s",
        settings.app_name,
        settings.environment,
        settings.voice_engine_base_url,
        settings.database_url.split("@")[-1],
    )

    app.state.voice_engines = VoiceEngines(settings)
    try:
        await client_settings.refresh()
    except Exception:
        # Read again on the first request; /health/ready reports the database.
        logger.exception("Client settings not read at startup")

    sync_task: asyncio.Task[None] | None = None
    if settings.agent_sync_interval_minutes > 0:
        sync_task = asyncio.create_task(
            _sync_loop(app, settings.agent_sync_interval_minutes)
        )
    single_call_sync_task: asyncio.Task[None] | None = None
    if settings.single_call_sync_interval_minutes > 0:
        single_call_sync_task = asyncio.create_task(
            _single_call_sync_loop(app, settings.single_call_sync_interval_minutes)
        )

    try:
        yield
    finally:
        if sync_task is not None:
            sync_task.cancel()
        if single_call_sync_task is not None:
            single_call_sync_task.cancel()
        await app.state.voice_engines.aclose()
        await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        summary="Multi-tenant voice-calling micro-service over a shared voice engine.",
        lifespan=lifespan,
    )

    # Starlette wraps outermost = most-recently added, so AuthMiddleware (added
    # first) ends up inner to RequestContextMiddleware (added second) — a
    # rejected request still carries a request id and gets logged.
    app.add_middleware(AuthMiddleware)
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    app.include_router(health.router)
    app.include_router(webhooks.router)
    app.include_router(admin.router, prefix="/v1")
    app.include_router(me.router, prefix="/v1")

    app.include_router(calls.router, prefix="/v1")
    app.include_router(analytics.router, prefix="/v1")
    app.include_router(batches.router, prefix="/v1")
    app.include_router(phone_numbers.router, prefix="/v1")
    app.include_router(agents.router, prefix="/v1")
    app.include_router(master_data.router, prefix="/v1")
    app.include_router(workflows.router, prefix="/v1")
    app.include_router(dates.router, prefix="/v1")

    return app


app = create_app()
