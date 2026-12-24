"""Health, readiness, and migration startup probe endpoints."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import check_database_connection, get_db
from app.core.storage import get_storage_client

_STARTED_AT = time.monotonic()

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Liveness response payload for Render/Docker health probes."""

    status: str
    service: str
    version: str
    environment: str
    uptime_seconds: float
    storage_backend: str


class ReadinessResponse(BaseModel):
    """Readiness response payload checking database and persistent object storage."""

    status: str
    database: str
    storage: str


class StartupResponse(BaseModel):
    """Migration verification payload checking Alembic schema revision."""

    status: str
    database: str
    alembic_revision: str | None


@router.get("/health", response_model=HealthResponse, status_code=status.HTTP_200_OK)
def liveness(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Return lightweight process liveness status (zero DB round-trip for fast wakeups)."""
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        uptime_seconds=round(time.monotonic() - _STARTED_AT, 2),
        storage_backend=settings.resolved_storage_backend,
    )


@router.get("/health/ready", response_model=ReadinessResponse)
def readiness(
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReadinessResponse:
    """Verify database connectivity and persistent storage health before accepting traffic."""
    db_ok = False
    try:
        check_database_connection(db)
        db_ok = True
    except Exception:
        db_ok = False

    storage_ok = False
    storage_state = "unconfigured"
    try:
        storage_ok, storage_state = get_storage_client(settings).check_health()
    except Exception:
        storage_ok = False
        storage_state = "error"

    if db_ok and storage_ok:
        return ReadinessResponse(status="ready", database="connected", storage=storage_state)

    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status="degraded",
        database="connected" if db_ok else "disconnected",
        storage=storage_state,
    )


@router.get("/health/startup", response_model=StartupResponse)
def startup_migrations_check(
    response: Response,
    db: Session = Depends(get_db),
) -> StartupResponse:
    """Verify database connection and current Alembic migration revision."""
    try:
        check_database_connection(db)
        rev = db.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
        return StartupResponse(
            status="ok" if rev else "unmigrated",
            database="connected",
            alembic_revision=str(rev) if rev else None,
        )
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return StartupResponse(status="degraded", database="disconnected", alembic_revision=None)
