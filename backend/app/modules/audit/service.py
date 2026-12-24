"""Immutable audit logging service."""

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import request_id_ctx
from app.modules.audit.models import AuditLog


def record_audit_log(
    db: Session,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    action: str,
    resource_type: str,
    resource_id: str | uuid.UUID,
    before_state: dict[str, Any] | None = None,
    after_state: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an immutable audit event within the caller's database transaction."""
    entry = AuditLog(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        request_id=request_id_ctx.get(),
        before_state=before_state,
        after_state=after_state,
    )
    db.add(entry)
    return entry
