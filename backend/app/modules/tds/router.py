"""FastAPI router for versioned TDS rules, Tally working sync, verification, & payment reports."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import Permission, TenantContext, require_permission
from app.modules.reporting.aging_service import (
    DefaultReminderDeliveryClient,
    ReminderDeliveryClient,
)
from app.modules.tds import service as tds_service
from app.modules.tds.models import TdsDeductionStatus
from app.modules.tds.schemas import (
    TdsDashboardResponse,
    TdsEntryVerifyRequest,
    TdsInvoiceEntryResponse,
    TdsMarkPaidRequest,
    TdsMonthlySummaryResponse,
    TdsProcessRemindersResponse,
    TdsReminderCreate,
    TdsReminderResponse,
    TdsRuleCreate,
    TdsRuleResponse,
    TdsSyncRequest,
    TdsVerifyRequest,
)

router = APIRouter(prefix="/tds", tags=["tds"])


def get_tds_reminder_delivery_client() -> ReminderDeliveryClient:
    return DefaultReminderDeliveryClient()


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "tds",
        "status": "active",
        "description": (
            "Versioned TDS rule engine, Tally monitoring, verification, and challan tracking."
        ),
    }


@router.get("/rules", response_model=list[TdsRuleResponse])
def list_tds_rules(
    active_only: bool = False,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[TdsRuleResponse]:
    return [
        TdsRuleResponse.model_validate(r)
        for r in tds_service.list_rules(db, ctx=ctx, active_only=active_only)
    ]


@router.post("/rules", response_model=TdsRuleResponse, status_code=status.HTTP_201_CREATED)
def publish_tds_rule_version(
    payload: TdsRuleCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> TdsRuleResponse:
    rule = tds_service.create_or_version_rule(db, ctx=ctx, payload=payload)
    return TdsRuleResponse.model_validate(rule)


@router.post("/sync", response_model=TdsDashboardResponse)
def sync_tds_vouchers(
    payload: TdsSyncRequest,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> TdsDashboardResponse:
    queued_jobs = tds_service.sync_tds_from_tally(
        db,
        ctx=ctx,
        tally_connection_id=payload.tally_connection_id,
        refresh_from_tally=payload.refresh_from_tally,
        period_month=payload.period_month,
    )
    return tds_service.build_tds_dashboard(
        db,
        ctx=ctx,
        period_month=payload.period_month,
        queued_sync_job_ids=queued_jobs,
    )


@router.get("/dashboard", response_model=TdsDashboardResponse)
def get_tds_dashboard(
    period_month: str | None = None,
    as_of_date: date | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> TdsDashboardResponse:
    return tds_service.build_tds_dashboard(
        db, ctx=ctx, period_month=period_month, as_of_date=as_of_date
    )


@router.get("/invoices", response_model=list[TdsInvoiceEntryResponse])
def list_tds_invoices(
    period_month: str | None = None,
    section_code: str | None = None,
    deduction_status: TdsDeductionStatus | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[TdsInvoiceEntryResponse]:
    dash = tds_service.build_tds_dashboard(db, ctx=ctx, period_month=period_month)
    items = dash.invoices
    if section_code:
        sec_up = section_code.strip().upper()
        items = [i for i in items if (i.matched_section_code or "").upper() == sec_up]
    if deduction_status is not None:
        items = [i for i in items if i.deduction_status == deduction_status]
    return items


@router.post("/invoices/{entry_id}/verify", response_model=TdsInvoiceEntryResponse)
def verify_tds_invoice_entry(
    entry_id: uuid.UUID,
    payload: TdsEntryVerifyRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TdsInvoiceEntryResponse:
    entry = tds_service.verify_invoice_entry(db, ctx=ctx, entry_id=entry_id, payload=payload)
    return TdsInvoiceEntryResponse.model_validate(entry)


@router.get("/monthly", response_model=list[TdsMonthlySummaryResponse])
def list_tds_monthly_summaries(
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[TdsMonthlySummaryResponse]:
    return tds_service.build_tds_dashboard(db, ctx=ctx).monthly_summaries


@router.post("/monthly/{period_month}/verify", response_model=TdsMonthlySummaryResponse)
def verify_monthly_tds_working(
    period_month: str,
    payload: TdsVerifyRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TdsMonthlySummaryResponse:
    summary = tds_service.verify_monthly_summary(
        db, ctx=ctx, period_month=period_month, payload=payload
    )
    return TdsMonthlySummaryResponse.model_validate(summary)


@router.post(
    "/monthly/{period_month}/check-tally-payment", response_model=TdsMonthlySummaryResponse
)
def check_tally_tds_payment(
    period_month: str,
    as_of_date: date | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> TdsMonthlySummaryResponse:
    summary = tds_service.check_tally_payment_for_month(
        db, ctx=ctx, period_month=period_month, as_of_date=as_of_date
    )
    return TdsMonthlySummaryResponse.model_validate(summary)


@router.post("/monthly/{period_month}/mark-paid", response_model=TdsMonthlySummaryResponse)
def mark_tds_obligation_paid(
    period_month: str,
    payload: TdsMarkPaidRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TdsMonthlySummaryResponse:
    summary = tds_service.mark_monthly_obligation_paid(
        db, ctx=ctx, period_month=period_month, payload=payload
    )
    return TdsMonthlySummaryResponse.model_validate(summary)


@router.post("/reminders", response_model=TdsReminderResponse, status_code=status.HTTP_201_CREATED)
def schedule_tds_payment_reminder(
    payload: TdsReminderCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TdsReminderResponse:
    rem = tds_service.schedule_tds_reminder(db, ctx=ctx, payload=payload)
    return TdsReminderResponse.model_validate(rem)


@router.post("/reminders/process", response_model=TdsProcessRemindersResponse)
def process_due_tds_reminders(
    as_of_time: datetime | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
    delivery_client: ReminderDeliveryClient = Depends(get_tds_reminder_delivery_client),
) -> TdsProcessRemindersResponse:
    return tds_service.process_due_tds_reminders(
        db, ctx=ctx, as_of_time=as_of_time, delivery_client=delivery_client
    )


@router.get("/reports/export")
def export_tds_report(
    period_month: str | None = None,
    format: str = "pdf",  # noqa: A002
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> Response:
    content, media_type, fname = tds_service.generate_monthly_tds_report_bytes(
        db, ctx=ctx, period_month=period_month, file_format=format
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )
