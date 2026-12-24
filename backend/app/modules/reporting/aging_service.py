"""Receivables & Payables Aging calculation, Tally sync, reminders, and statement exports."""

from __future__ import annotations

import io
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

import openpyxl
import pymupdf as fitz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.financial import round_money
from app.core.security import TenantContext
from app.modules.accounting.automation_service import _resolve_tally_connection
from app.modules.accounting.journal_service import _parse_date_cell, _parse_decimal_cell
from app.modules.accounting.models import (
    IngestionChannelConfig,
    IngestionChannelType,
    TradeTransaction,
)
from app.modules.audit.service import record_audit_log
from app.modules.documents.models import DocumentRecord
from app.modules.integrations.models import (
    TallyCommandType,
    TallyJobStatus,
    TallySyncJob,
    TallyVoucher,
    TallyVoucherType,
)
from app.modules.integrations.tally import service as tally_service
from app.modules.integrations.tally.schemas import TallyReadJobRequest
from app.modules.notifications.router import create_notification
from app.modules.organizations.models import CompanySetting, Organization
from app.modules.reporting.models import (
    AgingBucket,
    AgingInvoiceRecord,
    AgingPaymentRecord,
    AgingSide,
    PaymentReminderSchedule,
    ReminderStatus,
)
from app.modules.reporting.schemas import (
    AgingAlertItem,
    AgingBucketTotals,
    AgingDashboardResponse,
    AgingInvoiceItem,
    AgingPartySummary,
    AgingPaymentItem,
    PaymentReminderResponse,
    PaymentReminderScheduleCreate,
    ProcessRemindersResponse,
)

TERMS_REGEX = re.compile(
    r"(?:payment\s*terms?|terms)\s*[:=-]?\s*(due\s*on\s*receipt|immediate|cod|net\s*\d+|\d+\s*days?|\d+d)",
    re.I,
)
STANDALONE_NET_REGEX = re.compile(r"\b(?:net\s*(\d+)|(\d+)\s*days?)\b", re.I)


class ReminderDeliveryClient(Protocol):
    """Protocol for dispatching scheduled AR/AP payment reminders via configured channels."""

    def send_email(
        self,
        *,
        from_address: str,
        to_address: str,
        subject: str,
        body: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]: ...

    def send_whatsapp(
        self,
        *,
        phone_number_id: str,
        to_phone: str,
        message: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]: ...


class DefaultReminderDeliveryClient:
    """Deterministic outbound delivery adapter recording structured dispatch receipts."""

    def send_email(
        self,
        *,
        from_address: str,
        to_address: str,
        subject: str,
        body: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "channel": "email",
            "from": from_address,
            "to": to_address,
            "subject": subject,
            "body_preview": body[:200],
            "status": "dispatched",
            "metadata": metadata,
        }

    def send_whatsapp(
        self,
        *,
        phone_number_id: str,
        to_phone: str,
        message: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "channel": "whatsapp_business",
            "phone_number_id": phone_number_id,
            "to": to_phone,
            "message_preview": message[:200],
            "status": "dispatched",
            "metadata": metadata,
        }


def parse_payment_terms(raw_text: str | None, *, default_days: int = 30) -> tuple[str, int]:
    """Extract normalized payment terms label and day count deterministically."""
    if raw_text and raw_text.strip():
        txt = raw_text.strip()
        m = TERMS_REGEX.search(txt)
        token = m.group(1).strip() if m else txt
        low = token.lower()
        if any(k in low for k in ("due on receipt", "immediate", "cod")):
            return "Due on Receipt", 0
        net_m = STANDALONE_NET_REGEX.search(low)
        if net_m:
            days = int(net_m.group(1) or net_m.group(2))
            return f"Net {days}", days
        short_d = re.fullmatch(r"(\d+)\s*d?", low)
        if short_d:
            days = int(short_d.group(1))
            return f"Net {days}", days
    return f"Net {default_days}", default_days


def categorize_aging(
    *,
    as_of_date: date,
    due_date: date,
) -> tuple[int, int, AgingBucket]:
    """Compute overdue days, days until due, and 5-tier aging bucket."""
    delta = (as_of_date - due_date).days
    if delta < 0:
        return 0, abs(delta), AgingBucket.NOT_DUE
    if delta <= 30:
        return delta, 0, AgingBucket.DAYS_0_30
    if delta <= 60:
        return delta, 0, AgingBucket.DAYS_31_60
    if delta <= 90:
        return delta, 0, AgingBucket.DAYS_61_90
    return delta, 0, AgingBucket.ABOVE_90


def _ensure_tz(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def sync_aging_from_tally(
    db: Session,
    *,
    ctx: TenantContext,
    tally_connection_id: uuid.UUID | None = None,
    refresh_from_tally: bool = False,
) -> list[uuid.UUID]:
    """Sync Tally invoices, bills, and payments, recalculate balances, and stop paid reminders."""
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tally_connection_id
    )
    queued_jobs: list[uuid.UUID] = []
    if refresh_from_tally and conn is not None:
        for op in (
            TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES,
            TallyCommandType.FETCH_OUTSTANDING_PAYABLES,
            TallyCommandType.FETCH_SALES_VOUCHERS,
            TallyCommandType.FETCH_PURCHASE_VOUCHERS,
            TallyCommandType.FETCH_RECEIPT_VOUCHERS,
            TallyCommandType.FETCH_PAYMENT_VOUCHERS,
        ):
            job = tally_service.queue_read_job(
                db,
                ctx=ctx,
                payload=TallyReadJobRequest(connection_id=conn.id, operation=op),
            )
            queued_jobs.append(job.id)

    org_setting = db.scalar(
        select(CompanySetting).where(CompanySetting.organization_id == ctx.organization_id)
    )
    default_terms_days = org_setting.default_payment_terms_days if org_setting else 30

    # Map linked trade transactions -> documents for extracted payment_terms / due_date hints
    doc_terms_by_voucher: dict[uuid.UUID, tuple[str | None, date | None]] = {}
    trade_txs = db.scalars(
        select(TradeTransaction).where(
            TradeTransaction.organization_id == ctx.organization_id,
            TradeTransaction.tally_voucher_id.is_not(None),
        )
    ).all()
    for tx in trade_txs:
        assert tx.tally_voucher_id is not None
        doc = db.scalar(select(DocumentRecord).where(DocumentRecord.id == tx.source_document_id))
        p_terms = (
            str((doc.extracted_data or {}).get("payment_terms") or "") if doc else ""
        ) or None
        doc_terms_by_voucher[tx.tally_voucher_id] = (p_terms, tx.due_date)

    # Pull Tally Bills Receivable / Payable pending hints
    bill_hints: dict[tuple[AgingSide, str], dict[str, Any]] = {}
    bill_jobs = db.scalars(
        select(TallySyncJob).where(
            TallySyncJob.organization_id == ctx.organization_id,
            TallySyncJob.status == TallyJobStatus.SUCCEEDED,
            TallySyncJob.operation.in_(
                [
                    TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES,
                    TallyCommandType.FETCH_OUTSTANDING_PAYABLES,
                ]
            ),
        )
    ).all()
    for job in bill_jobs:
        side = (
            AgingSide.RECEIVABLE
            if job.operation == TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES
            else AgingSide.PAYABLE
        )
        for bill in (job.result_payload or {}).get("bills", []):
            bref = str(bill.get("bill_ref") or bill.get("bill_name") or "").strip()
            if not bref:
                continue
            dt_bill, _ = _parse_date_cell(bill.get("bill_date"))
            dt_due, _ = _parse_date_cell(bill.get("due_date"))
            pend, _ = _parse_decimal_cell(bill.get("pending_amount") or bill.get("closing_balance"))
            bill_hints[(side, bref.upper())] = {
                "bill_ref": bref,
                "party_name": str(bill.get("party_name") or "").strip() or "Unknown Party",
                "bill_date": dt_bill or date.today(),
                "due_date": dt_due,
                "pending_amount": pend or Decimal("0.0000"),
            }

    vouchers = list(
        db.scalars(
            select(TallyVoucher)
            .where(TallyVoucher.organization_id == ctx.organization_id)
            .order_by(TallyVoucher.voucher_date.asc(), TallyVoucher.created_at.asc())
        ).all()
    )

    # 1. Upsert Sales/Purchase invoices
    for v in vouchers:
        if v.voucher_type not in (TallyVoucherType.SALES, TallyVoucherType.PURCHASE):
            continue
        side = (
            AgingSide.RECEIVABLE if v.voucher_type == TallyVoucherType.SALES else AgingSide.PAYABLE
        )
        inv_num = (v.voucher_number or v.external_reference).strip()
        party = (v.party_ledger_name or "Unspecified Party").strip()
        doc_terms, doc_due = doc_terms_by_voucher.get(v.id, (None, None))
        terms_source = doc_terms or v.narration
        terms_label, terms_days = parse_payment_terms(terms_source, default_days=default_terms_days)

        # Compute due_date from payment terms when specified, or document/bill due_date
        computed_due = v.voucher_date + timedelta(days=terms_days)
        if TERMS_REGEX.search(terms_source or "") or doc_terms:
            due_dt = computed_due
        elif doc_due is not None:
            due_dt = doc_due
            terms_days = max(0, (due_dt - v.voucher_date).days)
            terms_label = f"Net {terms_days}" if terms_days > 0 else "Due on Receipt"
        elif (side, inv_num.upper()) in bill_hints and bill_hints[(side, inv_num.upper())][
            "due_date"
        ]:
            due_dt = bill_hints[(side, inv_num.upper())]["due_date"]
            terms_days = max(0, (due_dt - v.voucher_date).days)
            terms_label = f"Net {terms_days}" if terms_days > 0 else "Due on Receipt"
        else:
            due_dt = computed_due

        existing_inv = db.scalar(
            select(AgingInvoiceRecord).where(
                AgingInvoiceRecord.organization_id == ctx.organization_id,
                AgingInvoiceRecord.side == side,
                AgingInvoiceRecord.invoice_number == inv_num,
                AgingInvoiceRecord.party_name == party,
            )
        )
        orig_amt = round_money(v.total_amount)
        if existing_inv is None:
            db.add(
                AgingInvoiceRecord(
                    organization_id=ctx.organization_id,
                    tally_connection_id=v.connection_id,
                    tally_voucher_id=v.id,
                    side=side,
                    party_name=party,
                    invoice_number=inv_num,
                    invoice_date=v.voucher_date,
                    payment_terms_text=terms_label,
                    payment_terms_days=terms_days,
                    due_date=due_dt,
                    original_amount=orig_amt,
                    paid_amount=Decimal("0.0000"),
                    outstanding_amount=orig_amt,
                    status="open",
                    source_narration=v.narration,
                )
            )
        else:
            existing_inv.tally_voucher_id = v.id
            existing_inv.invoice_date = v.voucher_date
            existing_inv.payment_terms_text = terms_label
            existing_inv.payment_terms_days = terms_days
            existing_inv.due_date = due_dt
            existing_inv.original_amount = orig_amt
            existing_inv.source_narration = v.narration

    # Add standalone outstanding bills from Tally Bill reports not yet backed by Sales/Purchase
    for (b_side, _), hint in bill_hints.items():
        b_inv = hint["bill_ref"]
        b_party = hint["party_name"]
        exists = db.scalar(
            select(AgingInvoiceRecord).where(
                AgingInvoiceRecord.organization_id == ctx.organization_id,
                AgingInvoiceRecord.side == b_side,
                AgingInvoiceRecord.invoice_number == b_inv,
                AgingInvoiceRecord.party_name == b_party,
            )
        )
        if exists is None:
            b_dt = hint["bill_date"]
            b_due = hint["due_date"] or (b_dt + timedelta(days=default_terms_days))
            t_days = max(0, (b_due - b_dt).days)
            pend = round_money(hint["pending_amount"])
            db.add(
                AgingInvoiceRecord(
                    organization_id=ctx.organization_id,
                    tally_connection_id=conn.id if conn else None,
                    side=b_side,
                    party_name=b_party,
                    invoice_number=b_inv,
                    invoice_date=b_dt,
                    payment_terms_text=f"Net {t_days}" if t_days > 0 else "Due on Receipt",
                    payment_terms_days=t_days,
                    due_date=b_due,
                    original_amount=pend,
                    paid_amount=Decimal("0.0000"),
                    outstanding_amount=pend,
                    status="open",
                )
            )

    db.flush()

    # 2. Upsert Receipt / Payment vouchers into Payment History & allocate against invoices
    for v in vouchers:
        if v.voucher_type not in (TallyVoucherType.RECEIPT, TallyVoucherType.PAYMENT):
            continue
        p_side = (
            AgingSide.RECEIVABLE
            if v.voucher_type == TallyVoucherType.RECEIPT
            else AgingSide.PAYABLE
        )
        p_ref = (v.voucher_number or v.external_reference).strip()
        p_party = (v.party_ledger_name or "Unspecified Party").strip()
        existing_pay = db.scalar(
            select(AgingPaymentRecord).where(
                AgingPaymentRecord.organization_id == ctx.organization_id,
                AgingPaymentRecord.side == p_side,
                AgingPaymentRecord.voucher_reference == p_ref,
            )
        )
        p_amt = round_money(v.total_amount)
        if existing_pay is None:
            db.add(
                AgingPaymentRecord(
                    organization_id=ctx.organization_id,
                    tally_voucher_id=v.id,
                    side=p_side,
                    party_name=p_party,
                    voucher_reference=p_ref,
                    payment_date=v.voucher_date,
                    amount=p_amt,
                    allocated_invoice_numbers=[],
                    narration=v.narration,
                )
            )
        else:
            existing_pay.amount = p_amt
            existing_pay.payment_date = v.voucher_date
            existing_pay.party_name = p_party
            existing_pay.narration = v.narration

    db.flush()

    # 3. Deterministic Payment Allocation (Explicit Invoice Ref -> Party FIFO)
    all_invoices = list(
        db.scalars(
            select(AgingInvoiceRecord)
            .where(AgingInvoiceRecord.organization_id == ctx.organization_id)
            .order_by(AgingInvoiceRecord.invoice_date.asc(), AgingInvoiceRecord.created_at.asc())
        ).all()
    )
    all_payments = list(
        db.scalars(
            select(AgingPaymentRecord)
            .where(AgingPaymentRecord.organization_id == ctx.organization_id)
            .order_by(AgingPaymentRecord.payment_date.asc(), AgingPaymentRecord.created_at.asc())
        ).all()
    )

    for inv in all_invoices:
        inv.paid_amount = Decimal("0.0000")
        inv.outstanding_amount = round_money(inv.original_amount)

    for pay in all_payments:
        remaining_pay = round_money(pay.amount)
        allocated_refs: list[str] = []
        search_blob = f"{pay.voucher_reference} {pay.narration or ''}".upper()

        # Pass A: explicit invoice number reference in voucher ref / narration
        for inv in all_invoices:
            if remaining_pay <= 0:
                break
            if inv.side != pay.side or inv.outstanding_amount <= 0:
                continue
            if inv.invoice_number.upper() in search_blob:
                take = min(remaining_pay, inv.outstanding_amount)
                inv.paid_amount = round_money(inv.paid_amount + take)
                inv.outstanding_amount = round_money(inv.original_amount - inv.paid_amount)
                remaining_pay = round_money(remaining_pay - take)
                if inv.invoice_number not in allocated_refs:
                    allocated_refs.append(inv.invoice_number)

        # Pass B: FIFO by party name for remaining unallocated receipt/payment
        if remaining_pay > 0:
            for inv in all_invoices:
                if remaining_pay <= 0:
                    break
                if (
                    inv.side != pay.side
                    or inv.outstanding_amount <= 0
                    or inv.party_name.strip().lower() != pay.party_name.strip().lower()
                ):
                    continue
                take = min(remaining_pay, inv.outstanding_amount)
                inv.paid_amount = round_money(inv.paid_amount + take)
                inv.outstanding_amount = round_money(inv.original_amount - inv.paid_amount)
                remaining_pay = round_money(remaining_pay - take)
                if inv.invoice_number not in allocated_refs:
                    allocated_refs.append(inv.invoice_number)

        pay.allocated_invoice_numbers = allocated_refs

    for inv in all_invoices:
        if inv.outstanding_amount <= Decimal("0.00"):
            inv.outstanding_amount = Decimal("0.0000")
            inv.status = "paid"
        elif inv.paid_amount > Decimal("0.00"):
            inv.status = "partially_paid"
        else:
            inv.status = "open"

    # 4. Auto-stop scheduled reminders whenever full payment is detected in Tally
    paid_ids = [inv.id for inv in all_invoices if inv.status == "paid"]
    if paid_ids:
        pending_for_paid = list(
            db.scalars(
                select(PaymentReminderSchedule).where(
                    PaymentReminderSchedule.organization_id == ctx.organization_id,
                    PaymentReminderSchedule.aging_invoice_id.in_(paid_ids),
                    PaymentReminderSchedule.status == ReminderStatus.SCHEDULED,
                )
            ).all()
        )
        for rem in pending_for_paid:
            rem.status = ReminderStatus.CANCELLED_PAID
            rem.stopped_reason = "Payment detected in Tally"
            record_audit_log(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action="aging.reminder_stopped_paid",
                resource_type="payment_reminder_schedule",
                resource_id=rem.id,
                after_state={"reason": rem.stopped_reason},
            )

    db.commit()
    return queued_jobs


def _accumulate_bucket(
    totals: AgingBucketTotals,
    *,
    bucket: AgingBucket,
    amount: Decimal,
) -> None:
    if bucket == AgingBucket.NOT_DUE:
        totals.not_due = round_money(totals.not_due + amount)
    elif bucket == AgingBucket.DAYS_0_30:
        totals.days_0_30 = round_money(totals.days_0_30 + amount)
    elif bucket == AgingBucket.DAYS_31_60:
        totals.days_31_60 = round_money(totals.days_31_60 + amount)
    elif bucket == AgingBucket.DAYS_61_90:
        totals.days_61_90 = round_money(totals.days_61_90 + amount)
    else:
        totals.above_90 = round_money(totals.above_90 + amount)
    totals.total_outstanding = round_money(totals.total_outstanding + amount)


def build_aging_dashboard(
    db: Session,
    *,
    ctx: TenantContext,
    as_of_date: date | None = None,
    upcoming_window_days: int = 7,
    queued_sync_job_ids: list[uuid.UUID] | None = None,
) -> AgingDashboardResponse:
    """Compute customer & vendor aging reports, outstanding lists, alerts, and payment history."""
    ref_date = as_of_date or date.today()
    invoices = list(
        db.scalars(
            select(AgingInvoiceRecord)
            .where(AgingInvoiceRecord.organization_id == ctx.organization_id)
            .order_by(AgingInvoiceRecord.due_date.asc(), AgingInvoiceRecord.invoice_number.asc())
        ).all()
    )
    payments = list(
        db.scalars(
            select(AgingPaymentRecord)
            .where(AgingPaymentRecord.organization_id == ctx.organization_id)
            .order_by(AgingPaymentRecord.payment_date.desc())
        ).all()
    )
    reminders = list(
        db.scalars(
            select(PaymentReminderSchedule)
            .where(PaymentReminderSchedule.organization_id == ctx.organization_id)
            .order_by(PaymentReminderSchedule.created_at.desc())
        ).all()
    )

    rec_summary = AgingBucketTotals()
    pay_summary = AgingBucketTotals()
    cust_map: dict[str, AgingPartySummary] = {}
    vend_map: dict[str, AgingPartySummary] = {}

    out_receivables: list[AgingInvoiceItem] = []
    out_payables: list[AgingInvoiceItem] = []
    upcoming_alerts: list[AgingAlertItem] = []
    overdue_alerts: list[AgingAlertItem] = []

    for inv in invoices:
        overdue_days, until_due, bucket = categorize_aging(
            as_of_date=ref_date, due_date=inv.due_date
        )
        item = AgingInvoiceItem.model_validate(inv)
        item.overdue_days = overdue_days
        item.days_until_due = until_due
        item.aging_bucket = bucket

        if inv.side == AgingSide.RECEIVABLE:
            out_receivables.append(item)
            target_summary = rec_summary
            party_map = cust_map
        else:
            out_payables.append(item)
            target_summary = pay_summary
            party_map = vend_map

        if inv.party_name not in party_map:
            party_map[inv.party_name] = AgingPartySummary(
                party_name=inv.party_name,
                side=inv.side,
                invoice_count=0,
                original_total=Decimal("0.0000"),
                paid_total=Decimal("0.0000"),
                not_due=Decimal("0.0000"),
                days_0_30=Decimal("0.0000"),
                days_31_60=Decimal("0.0000"),
                days_61_90=Decimal("0.0000"),
                above_90=Decimal("0.0000"),
                total_outstanding=Decimal("0.0000"),
            )
        p_row = party_map[inv.party_name]
        p_row.invoice_count += 1
        p_row.original_total = round_money(p_row.original_total + inv.original_amount)
        p_row.paid_total = round_money(p_row.paid_total + inv.paid_amount)

        if inv.outstanding_amount > Decimal("0.00"):
            _accumulate_bucket(target_summary, bucket=bucket, amount=inv.outstanding_amount)
            if bucket == AgingBucket.NOT_DUE:
                p_row.not_due = round_money(p_row.not_due + inv.outstanding_amount)
            elif bucket == AgingBucket.DAYS_0_30:
                p_row.days_0_30 = round_money(p_row.days_0_30 + inv.outstanding_amount)
            elif bucket == AgingBucket.DAYS_31_60:
                p_row.days_31_60 = round_money(p_row.days_31_60 + inv.outstanding_amount)
            elif bucket == AgingBucket.DAYS_61_90:
                p_row.days_61_90 = round_money(p_row.days_61_90 + inv.outstanding_amount)
            else:
                p_row.above_90 = round_money(p_row.above_90 + inv.outstanding_amount)
            p_row.total_outstanding = round_money(p_row.total_outstanding + inv.outstanding_amount)

            if bucket == AgingBucket.NOT_DUE and until_due <= upcoming_window_days:
                upcoming_alerts.append(
                    AgingAlertItem(
                        aging_invoice_id=inv.id,
                        side=inv.side,
                        party_name=inv.party_name,
                        invoice_number=inv.invoice_number,
                        due_date=inv.due_date,
                        outstanding_amount=inv.outstanding_amount,
                        overdue_days=0,
                        days_until_due=until_due,
                        aging_bucket=bucket,
                        alert_type="upcoming_due",
                        severity="low",
                    )
                )
            elif bucket != AgingBucket.NOT_DUE:
                sev = (
                    "critical"
                    if bucket == AgingBucket.ABOVE_90
                    else (
                        "high"
                        if bucket == AgingBucket.DAYS_61_90
                        else ("medium" if bucket == AgingBucket.DAYS_31_60 else "low")
                    )
                )
                overdue_alerts.append(
                    AgingAlertItem(
                        aging_invoice_id=inv.id,
                        side=inv.side,
                        party_name=inv.party_name,
                        invoice_number=inv.invoice_number,
                        due_date=inv.due_date,
                        outstanding_amount=inv.outstanding_amount,
                        overdue_days=overdue_days,
                        days_until_due=0,
                        aging_bucket=bucket,
                        alert_type="overdue",
                        severity=sev,
                    )
                )

    customer_aging = sorted(cust_map.values(), key=lambda x: x.total_outstanding, reverse=True)
    vendor_aging = sorted(vend_map.values(), key=lambda x: x.total_outstanding, reverse=True)

    return AgingDashboardResponse(
        as_of_date=ref_date,
        receivable_summary=rec_summary,
        payable_summary=pay_summary,
        customer_aging=customer_aging,
        vendor_aging=vendor_aging,
        outstanding_receivables=out_receivables,
        outstanding_payables=out_payables,
        payment_history=[AgingPaymentItem.model_validate(p) for p in payments],
        upcoming_alerts=upcoming_alerts,
        overdue_alerts=overdue_alerts,
        scheduled_reminders=[PaymentReminderResponse.model_validate(r) for r in reminders],
        queued_sync_job_ids=queued_sync_job_ids or [],
    )


def _get_enabled_channel_config(
    db: Session,
    *,
    organization_id: uuid.UUID,
    channel: IngestionChannelType,
) -> IngestionChannelConfig:
    if channel not in (IngestionChannelType.EMAIL, IngestionChannelType.WHATSAPP_BUSINESS):
        raise AppError(
            "Payment reminders only support email or whatsapp_business channels.",
            status_code=400,
        )
    cfg = db.scalar(
        select(IngestionChannelConfig).where(
            IngestionChannelConfig.organization_id == organization_id,
            IngestionChannelConfig.channel_type == channel,
        )
    )
    if cfg is None or not cfg.is_enabled:
        raise AppError(
            message=f"Notification channel '{channel.value}' is not configured and enabled.",
            code="CHANNEL_NOT_CONFIGURED",
            status_code=400,
        )
    return cfg


def schedule_payment_reminder(
    db: Session,
    *,
    ctx: TenantContext,
    payload: PaymentReminderScheduleCreate,
) -> PaymentReminderSchedule:
    inv = db.scalar(
        select(AgingInvoiceRecord).where(
            AgingInvoiceRecord.id == payload.aging_invoice_id,
            AgingInvoiceRecord.organization_id == ctx.organization_id,
        )
    )
    if inv is None:
        raise NotFoundError("Aging invoice record not found in this organization.")
    if inv.outstanding_amount <= Decimal("0.00") or inv.status == "paid":
        raise AppError(
            message=f"Invoice {inv.invoice_number} is already fully paid.",
            code="INVOICE_ALREADY_PAID",
            status_code=422,
        )

    _get_enabled_channel_config(db, organization_id=ctx.organization_id, channel=payload.channel)

    sched_dt = _ensure_tz(payload.scheduled_for or datetime.now(UTC))
    dedup_key = (
        f"{inv.id}:{payload.channel.value}:{payload.reminder_kind}:{sched_dt.date().isoformat()}"
    )

    existing = db.scalar(
        select(PaymentReminderSchedule).where(
            PaymentReminderSchedule.organization_id == ctx.organization_id,
            PaymentReminderSchedule.dedup_key == dedup_key,
        )
    )
    if existing is not None:
        raise ConflictError(
            f"Duplicate reminder prevented: a {payload.reminder_kind} {payload.channel.value} "
            f"reminder for {inv.invoice_number} on {sched_dt.date().isoformat()} already exists."
        )

    rem = PaymentReminderSchedule(
        organization_id=ctx.organization_id,
        aging_invoice_id=inv.id,
        channel=payload.channel,
        recipient=payload.recipient.strip(),
        reminder_kind=payload.reminder_kind,
        scheduled_for=sched_dt,
        dedup_key=dedup_key,
        status=ReminderStatus.SCHEDULED,
    )
    db.add(rem)
    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="aging.reminder_scheduled",
        resource_type="payment_reminder_schedule",
        resource_id=rem.id,
        after_state={"invoice_number": inv.invoice_number, "channel": rem.channel.value},
    )
    db.commit()
    db.refresh(rem)
    return rem


def process_due_reminders(
    db: Session,
    *,
    ctx: TenantContext,
    as_of_time: datetime | None = None,
    delivery_client: ReminderDeliveryClient | None = None,
) -> ProcessRemindersResponse:
    """Refresh Tally payments to stop paid reminders, then dispatch due scheduled reminders."""
    sync_aging_from_tally(db, ctx=ctx)

    now = _ensure_tz(as_of_time or datetime.now(UTC))
    dispatcher = delivery_client or DefaultReminderDeliveryClient()

    due_rows = list(
        db.scalars(
            select(PaymentReminderSchedule)
            .where(
                PaymentReminderSchedule.organization_id == ctx.organization_id,
                PaymentReminderSchedule.scheduled_for <= now,
            )
            .order_by(PaymentReminderSchedule.scheduled_for.asc())
        ).all()
    )

    sent_cnt = 0
    stopped_cnt = 0
    processed_list: list[PaymentReminderSchedule] = []

    for rem in due_rows:
        if rem.status == ReminderStatus.CANCELLED_PAID:
            stopped_cnt += 1
            processed_list.append(rem)
            continue
        if rem.status != ReminderStatus.SCHEDULED:
            continue

        inv = db.scalar(
            select(AgingInvoiceRecord).where(AgingInvoiceRecord.id == rem.aging_invoice_id)
        )
        if inv is None or inv.outstanding_amount <= Decimal("0.00") or inv.status == "paid":
            rem.status = ReminderStatus.CANCELLED_PAID
            rem.stopped_reason = "Payment detected in Tally"
            stopped_cnt += 1
            processed_list.append(rem)
            continue

        cfg = _get_enabled_channel_config(
            db, organization_id=ctx.organization_id, channel=rem.channel
        )
        meta = {
            "aging_invoice_id": str(inv.id),
            "invoice_number": inv.invoice_number,
            "party_name": inv.party_name,
            "outstanding_amount": f"{inv.outstanding_amount:.2f}",
            "due_date": inv.due_date.isoformat(),
        }
        body = (
            f"Dear {inv.party_name}, reminder regarding invoice {inv.invoice_number} "
            f"(Due: {inv.due_date.isoformat()}) with outstanding balance "
            f"{inv.outstanding_amount:.2f}."
        )
        if rem.channel == IngestionChannelType.EMAIL:
            receipt = dispatcher.send_email(
                from_address=cfg.inbox_address or "billing@finpilot.ai",
                to_address=rem.recipient,
                subject=f"Payment Reminder: {inv.invoice_number}",
                body=body,
                metadata=meta,
            )
        else:
            receipt = dispatcher.send_whatsapp(
                phone_number_id=cfg.whatsapp_phone_number_id or "wa-default",
                to_phone=rem.recipient,
                message=body,
                metadata=meta,
            )

        rem.status = ReminderStatus.SENT
        rem.sent_at = now
        rem.delivery_payload = receipt
        create_notification(
            db,
            organization_id=ctx.organization_id,
            recipient_user_id=ctx.user_id,
            event_type="aging.reminder_sent",
            title=f"Reminder sent for {inv.invoice_number}",
            message=body,
            resource_type="payment_reminder_schedule",
            resource_id=rem.id,
        )
        sent_cnt += 1
        processed_list.append(rem)

    db.commit()
    return ProcessRemindersResponse(
        processed_count=len(processed_list),
        sent_count=sent_cnt,
        stopped_paid_count=stopped_cnt,
        reminders=[PaymentReminderResponse.model_validate(r) for r in processed_list],
    )


def generate_customer_statement_bytes(
    db: Session,
    *,
    ctx: TenantContext,
    party_name: str,
    file_format: str,
    as_of_date: date | None = None,
) -> tuple[bytes, str, str]:
    """Generate Customer Statement of Account as XLSX or PDF bytes."""
    ref_date = as_of_date or date.today()
    dashboard = build_aging_dashboard(db, ctx=ctx, as_of_date=ref_date)

    cust_invs = [
        i
        for i in dashboard.outstanding_receivables
        if i.party_name.strip().lower() == party_name.strip().lower()
    ]
    if not cust_invs:
        raise NotFoundError(f"No customer receivable records found for '{party_name}'.")

    cust_summary = next(
        (
            c
            for c in dashboard.customer_aging
            if c.party_name.strip().lower() == party_name.strip().lower()
        ),
        None,
    )
    cust_payments = [
        p
        for p in dashboard.payment_history
        if p.side == AgingSide.RECEIVABLE
        and p.party_name.strip().lower() == party_name.strip().lower()
    ]
    org = db.scalar(select(Organization).where(Organization.id == ctx.organization_id))
    org_name = org.name if org else "FinPilot Organization"
    canonical_party = cust_invs[0].party_name
    safe_slug = re.sub(r"[^a-z0-9]+", "_", canonical_party.lower()).strip("_")

    fmt = file_format.strip().lower()
    if fmt in ("xlsx", "excel"):
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "Customer Statement"
        ws.append([f"{org_name} - Customer Statement of Account"])
        ws.append(["Customer", canonical_party, "As-Of Date", ref_date.isoformat()])
        ws.append([])
        if cust_summary:
            ws.append(
                [
                    "Not Due",
                    "0-30 Days",
                    "31-60 Days",
                    "61-90 Days",
                    "Above 90 Days",
                    "Total Outstanding",
                ]
            )
            ws.append(
                [
                    f"{cust_summary.not_due:.2f}",
                    f"{cust_summary.days_0_30:.2f}",
                    f"{cust_summary.days_31_60:.2f}",
                    f"{cust_summary.days_61_90:.2f}",
                    f"{cust_summary.above_90:.2f}",
                    f"{cust_summary.total_outstanding:.2f}",
                ]
            )
            ws.append([])

        ws.append(
            [
                "Invoice No",
                "Invoice Date",
                "Terms",
                "Due Date",
                "Original Amt",
                "Paid Amt",
                "Outstanding Amt",
                "Overdue Days",
                "Aging Bucket",
                "Status",
            ]
        )
        for item in cust_invs:
            ws.append(
                [
                    item.invoice_number,
                    item.invoice_date.isoformat(),
                    item.payment_terms_text,
                    item.due_date.isoformat(),
                    f"{item.original_amount:.2f}",
                    f"{item.paid_amount:.2f}",
                    f"{item.outstanding_amount:.2f}",
                    item.overdue_days,
                    item.aging_bucket.value,
                    item.status,
                ]
            )

        if cust_payments:
            ws.append([])
            ws.append(["Payment Date", "Receipt Ref", "Amount", "Allocated Invoices", "Narration"])
            for pay in cust_payments:
                ws.append(
                    [
                        pay.payment_date.isoformat(),
                        pay.voucher_reference,
                        f"{pay.amount:.2f}",
                        ", ".join(pay.allocated_invoice_numbers),
                        pay.narration or "",
                    ]
                )

        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return (
            buf.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"statement_{safe_slug}.xlsx",
        )

    if fmt == "pdf":
        doc = fitz.open()
        page = doc.new_page()
        y = 50
        lines = [
            f"{org_name} - CUSTOMER STATEMENT OF ACCOUNT",
            f"Customer: {canonical_party}    As-Of Date: {ref_date.isoformat()}",
            "-" * 78,
        ]
        if cust_summary:
            lines.append(
                f"Aging Summary | NotDue: {cust_summary.not_due:.2f} | "
                f"0-30d: {cust_summary.days_0_30:.2f} | "
                f"31-60d: {cust_summary.days_31_60:.2f} | "
                f"61-90d: {cust_summary.days_61_90:.2f} | "
                f">90d: {cust_summary.above_90:.2f} | "
                f"TOTAL: {cust_summary.total_outstanding:.2f}"
            )
            lines.append("-" * 78)
        lines.append("INVOICES:")
        for item in cust_invs:
            lines.append(
                f"{item.invoice_number} | {item.invoice_date.isoformat()} | "
                f"{item.payment_terms_text} | Due {item.due_date.isoformat()} | "
                f"Orig {item.original_amount:.2f} | Paid {item.paid_amount:.2f} | "
                f"Bal {item.outstanding_amount:.2f} | "
                f"{item.aging_bucket.value} ({item.overdue_days}d)"
            )
        if cust_payments:
            lines.append("")
            lines.append("PAYMENT HISTORY:")
            for pay in cust_payments:
                lines.append(
                    f"{pay.payment_date.isoformat()} | {pay.voucher_reference} | "
                    f"{pay.amount:.2f} | Invoices: {', '.join(pay.allocated_invoice_numbers)}"
                )

        for ln in lines:
            if y > 780:
                page = doc.new_page()
                y = 50
            page.insert_text((36, y), ln, fontsize=9)
            y += 15

        pdf_bytes = bytes(doc.tobytes())
        doc.close()
        return pdf_bytes, "application/pdf", f"statement_{safe_slug}.pdf"

    raise AppError("Statement format must be 'pdf' or 'xlsx'.", status_code=400)
