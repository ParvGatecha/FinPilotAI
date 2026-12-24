"""FastAPI application entrypoint for FinPilot AI."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.api.v1 import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.modules.accounting import email_ingestion_service

logger = logging.getLogger("finpilot.startup")


async def _email_poll_loop(settings: Settings) -> None:
    """Periodically poll enabled Gmail/IMAP mailboxes and ingest invoice attachments."""
    while True:
        try:
            await asyncio.to_thread(email_ingestion_service.poll_all_enabled_mailboxes, settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Email IMAP poller iteration failed: %s", exc)
        await asyncio.sleep(settings.email_poll_interval_seconds)


def create_app() -> FastAPI:
    """Construct and configure the FastAPI modular monolith application."""
    settings = get_settings()
    configure_logging(settings.log_level)

    if settings.environment == "production":
        issues = settings.audit_production_readiness()
        if issues:
            logger.warning(
                "Production configuration warnings detected",
                extra={"extra_fields": {"issues": issues}},
            )

    @asynccontextmanager
    async def _lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        poller_task: asyncio.Task[None] | None = None
        if settings.email_imap_polling_enabled and settings.environment != "test":
            poller_task = asyncio.create_task(_email_poll_loop(settings))
        try:
            yield
        finally:
            if poller_task is not None:
                poller_task.cancel()
                with suppress(asyncio.CancelledError):
                    await poller_task

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=False if settings.environment == "production" else settings.debug,
        docs_url=None if settings.environment == "production" else "/docs",
        redoc_url=None if settings.environment == "production" else "/redoc",
        openapi_url=None if settings.environment == "production" else "/openapi.json",
        lifespan=_lifespan,
    )

    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=settings.cors_allow_methods,
        allow_headers=settings.cors_allow_headers,
        expose_headers=["X-Request-ID"],
    )

    register_exception_handlers(app)

    app.include_router(health_router)
    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)

    return app


app = create_app()
