"""Immutable compliance audit log query and operational traceability routes."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import Permission, TenantContext, require_permission
from app.modules.audit.models import AuditLog

router = APIRouter(prefix="/audit", tags=["audit"])


class AuditLogItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    actor_user_id: uuid.UUID | None
    action: str
    resource_type: str
    resource_id: str
    request_id: str | None
    before_state: dict[str, Any] | None
    after_state: dict[str, Any] | None
    created_at: datetime


class AuditLogPageResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[AuditLogItemResponse]


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "audit",
        "status": "active",
        "description": "Immutable compliance audit logs and operational traceability queries.",
    }


@router.get("/logs", response_model=AuditLogPageResponse)
def list_audit_logs(
    action: str | None = None,
    resource_type: str | None = None,
    search: str | None = None,
    sort_dir: str = Query(default="desc", pattern="^(asc|desc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> AuditLogPageResponse:
    filters: list[Any] = [AuditLog.organization_id == ctx.organization_id]
    if action:
        filters.append(AuditLog.action.ilike(f"%{action.strip()}%"))
    if resource_type:
        filters.append(AuditLog.resource_type == resource_type.strip())
    if search:
        term = f"%{search.strip()}%"
        filters.append(
            or_(
                AuditLog.action.ilike(term),
                AuditLog.resource_type.ilike(term),
                AuditLog.resource_id.ilike(term),
            )
        )

    total = int(db.scalar(select(func.count(AuditLog.id)).where(*filters)) or 0)
    order_col = AuditLog.created_at.asc() if sort_dir == "asc" else AuditLog.created_at.desc()
    rows = list(
        db.scalars(
            select(AuditLog)
            .where(*filters)
            .order_by(order_col)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return AuditLogPageResponse(
        total=total,
        page=page,
        page_size=page_size,
        items=[AuditLogItemResponse.model_validate(r) for r in rows],
    )
