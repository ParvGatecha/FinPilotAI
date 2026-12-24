"""SQLAlchemy 2.0 engine, session management, multi-tenant mixins, and PostgreSQL RLS helpers."""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime

from sqlalchemy import Connection, DateTime, Engine, ForeignKey, Uuid, create_engine, event, text
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    SessionTransaction,
    mapped_column,
    sessionmaker,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all SQLAlchemy models."""


class UUIDPrimaryKeyMixin:
    """Provides a UUID primary key column compatible with PostgreSQL and SQLite."""

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )


class TimestampMixin:
    """Provides UTC creation and update timestamps."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class TenantScopedMixin:
    """Enforces mandatory organization ownership on every business record."""

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )


def _create_engine() -> Engine:
    settings = get_settings()
    url = settings.database_url
    if url.startswith("sqlite"):
        return create_engine(
            url,
            echo=settings.db_echo,
            pool_pre_ping=True,
            connect_args={"check_same_thread": False},
        )

    # PostgreSQL / Supabase Pooler configuration (free-tier friendly)
    pg_connect_args: dict[str, object] = {
        "options": f"-c statement_timeout={settings.db_statement_timeout_ms}",
    }
    # Auto-enable NullPool when targeting Supabase Transaction Pooler (port 6543) or explicit flag
    use_null_pool = settings.db_use_null_pool or ":6543/" in url
    if use_null_pool:
        # Disable psycopg prepared statements for PgBouncer transaction-mode compatibility
        pg_connect_args["prepare_threshold"] = None
        return create_engine(
            url,
            echo=settings.db_echo,
            poolclass=NullPool,
            connect_args=pg_connect_args,
        )

    return create_engine(
        url,
        echo=settings.db_echo,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        connect_args=pg_connect_args,
    )


engine = _create_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def set_rls_context(
    db: Session,
    *,
    user_id: uuid.UUID | None = None,
    organization_id: uuid.UUID | None = None,
) -> None:
    """Bind tenant and user session variables for PostgreSQL Row Level Security.

    On PostgreSQL connections, sets transaction-local `app.current_user_id` and
    `app.current_organization_id` GUCs consumed by RLS policies, and stores the
    active context on `db.info` so any post-commit queries/refreshes within the
    same request automatically re-bind the GUCs when a new transaction begins.
    No-op on SQLite.
    """
    uid_str = str(user_id) if user_id else ""
    oid_str = str(organization_id) if organization_id else ""
    db.info["rls_active"] = True
    db.info["rls_uid"] = uid_str
    db.info["rls_oid"] = oid_str

    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return

    if db.in_transaction():
        db.execute(text("SELECT set_config('app.current_user_id', :uid, true)"), {"uid": uid_str})
        db.execute(
            text("SELECT set_config('app.current_organization_id', :oid, true)"),
            {"oid": oid_str},
        )


@event.listens_for(Session, "after_begin")
def _rebind_rls_on_new_transaction(
    session: Session,
    _transaction: SessionTransaction,
    connection: Connection,
) -> None:
    if connection.dialect.name != "postgresql" or not session.info.get("rls_active"):
        return

    connection.execute(
        text("SELECT set_config('app.current_user_id', :uid, true)"),
        {"uid": str(session.info.get("rls_uid", ""))},
    )
    connection.execute(
        text("SELECT set_config('app.current_organization_id', :oid, true)"),
        {"oid": str(session.info.get("rls_oid", ""))},
    )


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and ensure closure after request completion."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database_connection(db: Session) -> bool:
    """Verify database connectivity by executing a lightweight SELECT 1 probe."""
    db.execute(text("SELECT 1"))
    return True
