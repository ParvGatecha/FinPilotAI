"""Schemas, service, and router for organization-scoped workflow notifications."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.security import TenantContext, get_current_tenant_context
from app.modules.notifications.models import Notification


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    recipient_user_id: uuid.UUID
    event_type: str
    title: str
    message: str
    resource_type: str | None
    resource_id: str | None
    is_read: bool
    read_at: datetime | None
    created_at: datetime


def create_notification(
    db: Session,
    *,
    organization_id: uuid.UUID,
    recipient_user_id: uuid.UUID,
    event_type: str,
    title: str,
    message: str,
    resource_type: str | None = None,
    resource_id: str | uuid.UUID | None = None,
) -> Notification:
    item = Notification(
        organization_id=organization_id,
        recipient_user_id=recipient_user_id,
        event_type=event_type,
        title=title,
        message=message,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id else None,
    )
    db.add(item)
    return item


router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "notifications",
        "status": "active",
        "description": "Approval alerts, filing reminders, and operational notification delivery.",
    }


@router.get("", response_model=list[NotificationResponse])
def list_my_notifications(
    unread_only: bool = False,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[Notification]:
    stmt = select(Notification).where(
        Notification.organization_id == ctx.organization_id,
        Notification.recipient_user_id == ctx.user_id,
    )
    if unread_only:
        stmt = stmt.where(Notification.is_read.is_(False))
    return list(db.scalars(stmt.order_by(Notification.created_at.desc()).limit(100)).all())


@router.post("/{notification_id}/read", response_model=NotificationResponse)
def mark_notification_read(
    notification_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> Notification:
    item = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.organization_id == ctx.organization_id,
            Notification.recipient_user_id == ctx.user_id,
        )
    )
    if item is None:
        raise NotFoundError("Notification not found.")
    item.is_read = True
    item.read_at = datetime.now(UTC)
    db.commit()
    db.refresh(item)
    return item
