"""Idempotency utilities and database record model for financial operations."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.core.exceptions import ConflictError


class IdempotencyRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Stores idempotency keys and cached responses per organization and endpoint."""

    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "endpoint",
            "idempotency_key",
            name="uq_idempotency_org_endpoint_key",
        ),
    )

    endpoint: Mapped[str] = mapped_column(String(255), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def compute_request_hash(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hash of a JSON-serializable payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def lookup_idempotent_response(
    db: Session,
    organization_id: uuid.UUID,
    endpoint: str,
    idempotency_key: str,
    request_hash: str,
) -> IdempotencyRecord | None:
    """Retrieve an existing idempotency record, raising ConflictError on payload mismatch."""
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.organization_id == organization_id,
        IdempotencyRecord.endpoint == endpoint,
        IdempotencyRecord.idempotency_key == idempotency_key,
    )
    record = db.scalar(stmt)
    if record is None:
        return None
    if record.expires_at and record.expires_at < datetime.now(UTC):
        return None
    if record.request_hash != request_hash:
        raise ConflictError("Idempotency-Key was already used with a different request payload.")
    return record
