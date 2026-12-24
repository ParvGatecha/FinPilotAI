"""Reporting module router with Receivables/Payables Aging, Reminders, and Statement APIs."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.security import Permission, TenantContext, require_permission
from app.modules.reporting import aging_service, overview_service
from app.modules.reporting.aging_service import (
    DefaultReminderDeliveryClient,
    ReminderDeliveryClient,
)
from app.modules.reporting.models import AgingBucket, AgingSide
from app.modules.reporting.schemas import (
    AgingAlertItem,
    AgingDashboardResponse,
    AgingInvoiceItem,
    AgingPartySummary,
    AgingPaymentItem,
    AgingSyncRequest,
    PaymentReminderResponse,
    PaymentReminderScheduleCreate,
    ProcessRemindersResponse,
)

router = APIRouter(prefix="/reporting", tags=["reporting"])


def get_reminder_delivery_client() -> ReminderDeliveryClient:
    return DefaultReminderDeliveryClient()


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "reporting",
        "status": "active",
        "description": "Receivables/Payables aging, payment alerts, reminders, and statements.",
    }


@router.get("/financial-summary")
def get_financial_summary_guard(
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
) -> dict[str, str]:
    return {
        "organization_id": str(ctx.organization_id),
        "permission": Permission.REPORTS_VIEW.value,
    }


@router.post("/aging/sync", response_model=AgingDashboardResponse)
def sync_and_get_aging(
    payload: AgingSyncRequest,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> AgingDashboardResponse:
    queued_jobs = aging_service.sync_aging_from_tally(
        db,
        ctx=ctx,
        tally_connection_id=payload.tally_connection_id,
        refresh_from_tally=payload.refresh_from_tally,
    )
    return aging_service.build_aging_dashboard(db, ctx=ctx, queued_sync_job_ids=queued_jobs)


@router.get("/aging/dashboard", response_model=AgingDashboardResponse)
def get_aging_dashboard(
    as_of_date: date | None = None,
    upcoming_window_days: int = 7,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> AgingDashboardResponse:
    return aging_service.build_aging_dashboard(
        db, ctx=ctx, as_of_date=as_of_date, upcoming_window_days=upcoming_window_days
    )


@router.get("/aging/customers", response_model=list[AgingPartySummary])
def list_customer_aging(
    as_of_date: date | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[AgingPartySummary]:
    return aging_service.build_aging_dashboard(db, ctx=ctx, as_of_date=as_of_date).customer_aging


@router.get("/aging/vendors", response_model=list[AgingPartySummary])
def list_vendor_aging(
    as_of_date: date | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[AgingPartySummary]:
    return aging_service.build_aging_dashboard(db, ctx=ctx, as_of_date=as_of_date).vendor_aging


@router.get("/aging/invoices", response_model=list[AgingInvoiceItem])
def list_aging_invoices(
    side: AgingSide | None = None,
    bucket: AgingBucket | None = None,
    include_paid: bool = True,
    as_of_date: date | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[AgingInvoiceItem]:
    dash = aging_service.build_aging_dashboard(db, ctx=ctx, as_of_date=as_of_date)
    items: list[AgingInvoiceItem] = []
    if side in (None, AgingSide.RECEIVABLE):
        items.extend(dash.outstanding_receivables)
    if side in (None, AgingSide.PAYABLE):
        items.extend(dash.outstanding_payables)
    if not include_paid:
        items = [i for i in items if i.outstanding_amount > 0]
    if bucket is not None:
        items = [i for i in items if i.aging_bucket == bucket]
    return items


@router.get("/aging/payments", response_model=list[AgingPaymentItem])
def list_aging_payments(
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[AgingPaymentItem]:
    return aging_service.build_aging_dashboard(db, ctx=ctx).payment_history


@router.get("/aging/alerts")
def list_aging_alerts(
    as_of_date: date | None = None,
    upcoming_window_days: int = 7,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> dict[str, list[AgingAlertItem]]:
    dash = aging_service.build_aging_dashboard(
        db, ctx=ctx, as_of_date=as_of_date, upcoming_window_days=upcoming_window_days
    )
    return {
        "upcoming_alerts": dash.upcoming_alerts,
        "overdue_alerts": dash.overdue_alerts,
    }


@router.post(
    "/aging/reminders",
    response_model=PaymentReminderResponse,
    status_code=status.HTTP_201_CREATED,
)
def schedule_aging_reminder(
    payload: PaymentReminderScheduleCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> PaymentReminderResponse:
    rem = aging_service.schedule_payment_reminder(db, ctx=ctx, payload=payload)
    return PaymentReminderResponse.model_validate(rem)


@router.post("/aging/reminders/process", response_model=ProcessRemindersResponse)
def process_scheduled_aging_reminders(
    as_of_time: datetime | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
    delivery_client: ReminderDeliveryClient = Depends(get_reminder_delivery_client),
) -> ProcessRemindersResponse:
    return aging_service.process_due_reminders(
        db, ctx=ctx, as_of_time=as_of_time, delivery_client=delivery_client
    )


@router.get("/aging/customers/{party_name}/statement")
def download_customer_statement(
    party_name: str,
    format: str = "pdf",  # noqa: A002
    as_of_date: date | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> Response:
    content, media_type, fname = aging_service.generate_customer_statement_bytes(
        db, ctx=ctx, party_name=party_name, file_format=format, as_of_date=as_of_date
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/overview")
def get_unified_overview(
    as_of_date: date | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return overview_service.build_unified_overview(db, ctx=ctx, as_of_date=as_of_date)


@router.post("/demo-seed")
def trigger_demo_seed(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return overview_service.seed_development_demo_data(db, ctx=ctx, settings=settings)
