"""Business logic for TDS evaluation, Tally sync, verification, payment tracking, & reports."""

from __future__ import annotations

import io
import re
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import openpyxl
import pymupdf as fitz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.financial import round_money
from app.core.security import Permission, Role, TenantContext
from app.modules.accounting.automation_service import _resolve_tally_connection
from app.modules.accounting.models import IngestionChannelConfig, IngestionChannelType
from app.modules.audit.service import record_audit_log
from app.modules.integrations.models import (
    TallyCommandType,
    TallyMasterRecord,
    TallyVoucher,
    TallyVoucherType,
)
from app.modules.integrations.tally import service as tally_service
from app.modules.integrations.tally.schemas import TallyReadJobRequest
from app.modules.notifications.router import create_notification
from app.modules.organizations.models import Organization
from app.modules.reporting.aging_service import (
    DefaultReminderDeliveryClient,
    ReminderDeliveryClient,
)
from app.modules.tds.models import (
    TdsDeductionStatus,
    TdsInvoiceEntry,
    TdsMonthlySummary,
    TdsPaymentReminder,
    TdsPaymentStatus,
    TdsReminderStatus,
    TdsRule,
    TdsVerificationStatus,
)
from app.modules.tds.rules_engine import (
    TDS_LEDGER_REGEX,
    compute_financial_year,
    compute_tds_payment_due_date,
    ensure_default_rules,
    evaluate_tds_liability,
    extract_pan_and_payee_type,
    inspect_voucher_amounts,
    match_rule_for_voucher,
)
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
    TdsVerifyRequest,
)

AUTHORIZED_TDS_VERIFIER_ROLES: frozenset[Role] = frozenset(
    {
        Role.SUPER_ADMIN,
        Role.ORGANIZATION_OWNER,
        Role.ADMINISTRATOR,
        Role.ACCOUNTANT,
        Role.CHECKER,
    }
)
PERIOD_MONTH_NAME_MAP = {
    "01": ("jan", "january"),
    "02": ("feb", "february"),
    "03": ("mar", "march"),
    "04": ("apr", "april"),
    "05": ("may",),
    "06": ("jun", "june"),
    "07": ("jul", "july"),
    "08": ("aug", "august"),
    "09": ("sep", "sept", "september"),
    "10": ("oct", "october"),
    "11": ("nov", "november"),
    "12": ("dec", "december"),
}


def _ensure_tz(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _require_authorized_accountant_verifier(ctx: TenantContext) -> None:
    """Verify actor holds an accounting/checker role authorized for TDS sign-off & confirmation."""
    has_action_perm = (
        Permission.INVOICES_EDIT in ctx.permissions
        or Permission.INVOICES_APPROVE in ctx.permissions
        or Permission.VOUCHERS_POST in ctx.permissions
    )
    if ctx.role not in AUTHORIZED_TDS_VERIFIER_ROLES or not has_action_perm:
        raise ForbiddenError(
            "Authorized accountant verification permission is required for TDS compliance actions."
        )


def _normalize_invoice_number(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", raw.upper())


def _month_tokens(period_month: str) -> tuple[str, ...]:
    year, month = period_month.split("-")
    short_year = year[-2:]
    names = PERIOD_MONTH_NAME_MAP.get(month, ())
    tokens = [period_month, f"{month}/{year}", f"{month}-{year}"]
    for nm in names:
        tokens.extend([f"{nm} {year}", f"{nm}-{year}", f"{nm} {short_year}", f"{nm}-{short_year}"])
    return tuple(tokens)


def list_rules(db: Session, *, ctx: TenantContext, active_only: bool = False) -> list[TdsRule]:
    ensure_default_rules(db, organization_id=ctx.organization_id, created_by_user_id=ctx.user_id)
    db.commit()
    stmt = select(TdsRule).where(TdsRule.organization_id == ctx.organization_id)
    if active_only:
        stmt = stmt.where(TdsRule.is_active.is_(True))
    return list(
        db.scalars(
            stmt.order_by(
                TdsRule.section_code.asc(), TdsRule.rule_code.asc(), TdsRule.version.desc()
            )
        ).all()
    )


def create_or_version_rule(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TdsRuleCreate,
) -> TdsRule:
    """Create a new configurable TDS rule or publish a new version superseding prior versions."""
    _require_authorized_accountant_verifier(ctx)
    if payload.effective_to is not None and payload.effective_to < payload.effective_from:
        raise AppError("effective_to cannot precede effective_from.", status_code=422)

    ensure_default_rules(db, organization_id=ctx.organization_id, created_by_user_id=ctx.user_id)
    normalized_code = payload.rule_code.strip().upper()
    existing_versions = list(
        db.scalars(
            select(TdsRule)
            .where(
                TdsRule.organization_id == ctx.organization_id,
                TdsRule.rule_code == normalized_code,
            )
            .order_by(TdsRule.version.desc())
        ).all()
    )
    next_version = (existing_versions[0].version + 1) if existing_versions else 1

    new_rule = TdsRule(
        organization_id=ctx.organization_id,
        rule_code=normalized_code,
        section_code=payload.section_code.strip().upper(),
        version=next_version,
        title=payload.title.strip(),
        description=payload.description,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        rate_percent=payload.rate_percent,
        higher_rate_no_pan_percent=payload.higher_rate_no_pan_percent,
        single_transaction_threshold=payload.single_transaction_threshold,
        annual_cumulative_threshold=payload.annual_cumulative_threshold,
        due_day_of_next_month=payload.due_day_of_next_month,
        march_due_day=payload.march_due_day,
        conditions=payload.conditions,
        is_active=True,
        created_by_user_id=ctx.user_id,
    )
    db.add(new_rule)
    db.flush()

    for old in existing_versions:
        if old.is_active:
            old.superseded_by_rule_id = new_rule.id
            if old.effective_to is None and old.effective_from <= payload.effective_from:
                # Preserve historical effective window if new version takes over on a later date
                if payload.effective_from > old.effective_from:
                    old.effective_to = date.fromordinal(payload.effective_from.toordinal() - 1)
                else:
                    old.is_active = False

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tds.rule_version_published",
        resource_type="tds_rule",
        resource_id=new_rule.id,
        after_state={
            "rule_code": new_rule.rule_code,
            "section_code": new_rule.section_code,
            "version": new_rule.version,
            "rate_percent": str(new_rule.rate_percent),
            "effective_from": new_rule.effective_from.isoformat(),
        },
    )
    db.commit()
    db.refresh(new_rule)
    return new_rule


def sync_tds_from_tally(
    db: Session,
    *,
    ctx: TenantContext,
    tally_connection_id: uuid.UUID | None = None,
    refresh_from_tally: bool = False,
    period_month: str | None = None,
    as_of_date: date | None = None,
) -> list[uuid.UUID]:
    """Fetch Tally vouchers, evaluate versioned TDS rules, aggregate months, & check payments."""
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tally_connection_id
    )
    queued_jobs: list[uuid.UUID] = []
    if refresh_from_tally and conn is not None:
        for op in (
            TallyCommandType.FETCH_LEDGERS,
            TallyCommandType.FETCH_PURCHASE_VOUCHERS,
            TallyCommandType.FETCH_JOURNAL_VOUCHERS,
            TallyCommandType.FETCH_PAYMENT_VOUCHERS,
        ):
            job = tally_service.queue_read_job(
                db,
                ctx=ctx,
                payload=TallyReadJobRequest(connection_id=conn.id, operation=op),
            )
            queued_jobs.append(job.id)

    rules = ensure_default_rules(
        db, organization_id=ctx.organization_id, created_by_user_id=ctx.user_id
    )

    # Index Tally ledger masters for PAN/payee/section metadata
    masters = list(
        db.scalars(
            select(TallyMasterRecord).where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.master_type == "ledger",
            )
        ).all()
    )
    master_by_name: dict[str, TallyMasterRecord] = {m.name.strip().lower(): m for m in masters}

    vouchers = list(
        db.scalars(
            select(TallyVoucher)
            .where(TallyVoucher.organization_id == ctx.organization_id)
            .order_by(TallyVoucher.voucher_date.asc(), TallyVoucher.created_at.asc())
        ).all()
    )

    expense_vouchers = [
        v
        for v in vouchers
        if v.voucher_type in (TallyVoucherType.PURCHASE, TallyVoucherType.JOURNAL)
        and (period_month is None or v.voucher_date.strftime("%Y-%m") == period_month)
    ]

    # Cumulative FY taxable base tracker per (party_name_lower, section_code, fy)
    fy_cumulative: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    # Duplicate detection map per (party_name_lower, normalized_invoice_number) -> first entry
    seen_invoices: dict[tuple[str, str], TdsInvoiceEntry] = {}

    touched_months: set[str] = set()

    for v in expense_vouchers:
        inv_num = (v.voucher_number or v.external_reference).strip()
        party = (v.party_ledger_name or "Unspecified Party").strip()
        inv_period = v.voucher_date.strftime("%Y-%m")
        fy = compute_financial_year(v.voucher_date)
        touched_months.add(inv_period)

        master = master_by_name.get(party.lower())
        master_raw = master.raw_data if master else None
        master_gstin = master.gstin if master else None

        pan, payee_type = extract_pan_and_payee_type(
            party_name=party,
            party_gstin=v.party_gstin or master_gstin,
            narration=v.narration,
            master_raw_data=master_raw,
        )
        gross, gst_excl, tally_tds, exp_ledger, tds_ledger = inspect_voucher_amounts(
            entries=list(v.entries or []),
            total_amount=Decimal(v.total_amount),
            cgst_amount=Decimal(v.cgst_amount),
            sgst_amount=Decimal(v.sgst_amount),
            igst_amount=Decimal(v.igst_amount),
            party_ledger_name=party,
        )

        norm_inv = _normalize_invoice_number(inv_num)
        dup_key = (party.lower(), norm_inv)

        matched_rule = match_rule_for_voucher(
            rules=rules,
            inv_date=v.voucher_date,
            payee_type=payee_type,
            expense_ledger_name=exp_ledger,
            tds_ledger_name=tds_ledger,
            narration=v.narration,
            master_raw_data=master_raw,
        )

        # Duplicate safeguard: exclude duplicate invoices from cumulative/liability totals
        first_entry = seen_invoices.get(dup_key)
        is_duplicate = bool(first_entry is not None and first_entry.tally_voucher_id != v.id)

        if is_duplicate:
            assert first_entry is not None
            outcome_base = round_money(max(Decimal("0"), gross - gst_excl))
            due_dt = compute_tds_payment_due_date(v.voucher_date)
            computed_tds = Decimal("0.0000")
            rate_pct = Decimal("0.0000")
            thr_reason = f"duplicate_of_{first_entry.invoice_number}"
            status = TdsDeductionStatus.DUPLICATE
            variance = round_money(-tally_tds)
            dup_of_id = first_entry.id
            dup_reason = (
                f"Duplicate of voucher {first_entry.invoice_number} for {party} "
                f"({first_entry.invoice_date.isoformat()}); excluded from monthly TDS liability."
            )
        else:
            dup_of_id = None
            dup_reason = None
            prior_base = (
                fy_cumulative[(party.lower(), matched_rule.section_code, fy)]
                if matched_rule
                else Decimal("0")
            )
            outcome = evaluate_tds_liability(
                rule=matched_rule,
                inv_date=v.voucher_date,
                gross_amount=gross,
                gst_excluded_amount=gst_excl,
                party_pan=pan,
                prior_fy_section_cumulative_base=prior_base,
            )
            outcome_base = outcome.taxable_base
            due_dt = outcome.due_date
            computed_tds = outcome.computed_tds
            rate_pct = outcome.applicable_rate
            thr_reason = outcome.threshold_reason
            variance = round_money(computed_tds - tally_tds)

            if matched_rule is not None:
                fy_cumulative[(party.lower(), matched_rule.section_code, fy)] = round_money(
                    prior_base + outcome_base
                )

            if computed_tds > Decimal("0"):
                if tally_tds <= Decimal("0"):
                    status = TdsDeductionStatus.MISSING_TDS
                elif tally_tds + Decimal("1.00") < computed_tds:
                    status = TdsDeductionStatus.SHORT_DEDUCTED
                elif tally_tds > computed_tds + Decimal("1.00"):
                    status = TdsDeductionStatus.EXCESS_DEDUCTED
                else:
                    status = TdsDeductionStatus.DEDUCTED
            elif tally_tds > Decimal("0"):
                status = TdsDeductionStatus.EXCESS_DEDUCTED
            else:
                status = TdsDeductionStatus.NOT_APPLICABLE

        existing = db.scalar(
            select(TdsInvoiceEntry).where(
                TdsInvoiceEntry.organization_id == ctx.organization_id,
                TdsInvoiceEntry.tally_voucher_id == v.id,
            )
        )
        if existing is None:
            entry = TdsInvoiceEntry(
                organization_id=ctx.organization_id,
                tally_connection_id=v.connection_id,
                tally_voucher_id=v.id,
                tds_rule_id=matched_rule.id if matched_rule else None,
                invoice_number=inv_num,
                invoice_date=v.voucher_date,
                period_month=inv_period,
                financial_year=fy,
                party_name=party,
                party_pan=pan,
                payee_type=payee_type,
                expense_ledger_name=exp_ledger,
                matched_section_code=matched_rule.section_code if matched_rule else None,
                matched_rule_code=matched_rule.rule_code if matched_rule else None,
                matched_rule_version=matched_rule.version if matched_rule else None,
                gross_amount=gross,
                gst_excluded_amount=gst_excl,
                taxable_base_amount=outcome_base,
                applicable_rate_percent=rate_pct,
                threshold_reason=thr_reason,
                computed_tds_amount=computed_tds,
                tally_deducted_tds_amount=tally_tds,
                tally_tds_ledger_name=tds_ledger,
                variance_amount=variance,
                deduction_status=status,
                is_duplicate=is_duplicate,
                duplicate_of_entry_id=dup_of_id,
                duplicate_reason=dup_reason,
                payment_due_date=due_dt,
            )
            db.add(entry)
            db.flush()
            existing = entry
        else:
            existing.tds_rule_id = matched_rule.id if matched_rule else None
            existing.invoice_number = inv_num
            existing.invoice_date = v.voucher_date
            existing.period_month = inv_period
            existing.financial_year = fy
            existing.party_name = party
            existing.party_pan = pan
            existing.payee_type = payee_type
            existing.expense_ledger_name = exp_ledger
            existing.matched_section_code = matched_rule.section_code if matched_rule else None
            existing.matched_rule_code = matched_rule.rule_code if matched_rule else None
            existing.matched_rule_version = matched_rule.version if matched_rule else None
            existing.gross_amount = gross
            existing.gst_excluded_amount = gst_excl
            existing.taxable_base_amount = outcome_base
            existing.applicable_rate_percent = rate_pct
            existing.threshold_reason = thr_reason
            existing.computed_tds_amount = computed_tds
            existing.tally_deducted_tds_amount = tally_tds
            existing.tally_tds_ledger_name = tds_ledger
            existing.variance_amount = variance
            existing.deduction_status = status
            existing.is_duplicate = is_duplicate
            existing.duplicate_of_entry_id = dup_of_id
            existing.duplicate_reason = dup_reason
            existing.payment_due_date = due_dt

        if not is_duplicate and dup_key not in seen_invoices:
            seen_invoices[dup_key] = existing

    db.flush()

    # Aggregate Monthly TDS Totals and check Tally Payment Vouchers
    all_summaries_months = set(touched_months)
    if period_month:
        all_summaries_months.add(period_month)
    existing_periods = db.scalars(
        select(TdsMonthlySummary.period_month).where(
            TdsMonthlySummary.organization_id == ctx.organization_id
        )
    ).all()
    all_summaries_months.update(existing_periods)

    payment_vouchers = [v for v in vouchers if v.voucher_type == TallyVoucherType.PAYMENT]
    ref_today = as_of_date or date.today()

    for p_month in sorted(all_summaries_months):
        _rebuild_monthly_summary(
            db,
            organization_id=ctx.organization_id,
            period_month=p_month,
            payment_vouchers=payment_vouchers,
            as_of_date=ref_today,
        )

    db.commit()
    return queued_jobs


def _extract_tds_payment_voucher_amount(v: TallyVoucher) -> Decimal:
    """Return the TDS component debited on a Tally Payment voucher."""
    tds_debit = Decimal("0.0000")
    for entry in v.entries or []:
        ledger = str(entry.get("ledger_name") or "").strip()
        amt = round_money(entry.get("amount") or "0")
        if bool(entry.get("is_debit")) and TDS_LEDGER_REGEX.search(ledger):
            tds_debit = round_money(tds_debit + amt)
    if tds_debit > 0:
        return tds_debit
    party_low = (v.party_ledger_name or "").lower()
    if any(k in party_low for k in ("tds", "income tax", "nsdl", "challan")):
        return round_money(v.total_amount)
    return Decimal("0.0000")


def _rebuild_monthly_summary(
    db: Session,
    *,
    organization_id: uuid.UUID,
    period_month: str,
    payment_vouchers: list[TallyVoucher],
    as_of_date: date,
) -> TdsMonthlySummary | None:
    entries = list(
        db.scalars(
            select(TdsInvoiceEntry)
            .where(
                TdsInvoiceEntry.organization_id == organization_id,
                TdsInvoiceEntry.period_month == period_month,
            )
            .order_by(TdsInvoiceEntry.invoice_date.asc(), TdsInvoiceEntry.invoice_number.asc())
        ).all()
    )
    summary = db.scalar(
        select(TdsMonthlySummary).where(
            TdsMonthlySummary.organization_id == organization_id,
            TdsMonthlySummary.period_month == period_month,
        )
    )
    if not entries and summary is None:
        return None

    year, month = map(int, period_month.split("-"))
    sample_date = date(year, month, 1)
    fy = compute_financial_year(sample_date)
    due_date = entries[0].payment_due_date if entries else compute_tds_payment_due_date(sample_date)

    if summary is None:
        summary = TdsMonthlySummary(
            organization_id=organization_id,
            financial_year=fy,
            period_month=period_month,
            payment_due_date=due_date,
        )
        db.add(summary)
        db.flush()

    total_scanned = len(entries)
    with_tds = 0
    missing_tds = 0
    dup_count = 0
    tot_base = Decimal("0.0000")
    tot_computed = Decimal("0.0000")
    tot_tally = Decimal("0.0000")
    tot_shortfall = Decimal("0.0000")

    sec_map: dict[str, dict[str, Any]] = {}

    for e in entries:
        e.monthly_summary_id = summary.id
        if e.is_duplicate or e.deduction_status == TdsDeductionStatus.DUPLICATE:
            dup_count += 1
            continue

        tot_base = round_money(tot_base + e.taxable_base_amount)
        tot_computed = round_money(tot_computed + e.computed_tds_amount)
        tot_tally = round_money(tot_tally + e.tally_deducted_tds_amount)
        if e.variance_amount > 0:
            tot_shortfall = round_money(tot_shortfall + e.variance_amount)

        if e.tally_deducted_tds_amount > 0:
            with_tds += 1
        if e.deduction_status == TdsDeductionStatus.MISSING_TDS:
            missing_tds += 1

        sec = e.matched_section_code or "UNMAPPED"
        if sec not in sec_map:
            sec_map[sec] = {
                "section_code": sec,
                "invoice_count": 0,
                "taxable_base_amount": Decimal("0.0000"),
                "computed_tds_amount": Decimal("0.0000"),
                "tally_deducted_tds_amount": Decimal("0.0000"),
                "shortfall_amount": Decimal("0.0000"),
                "missing_tds_count": 0,
            }
        bucket = sec_map[sec]
        bucket["invoice_count"] += 1
        bucket["taxable_base_amount"] = round_money(
            bucket["taxable_base_amount"] + e.taxable_base_amount
        )
        bucket["computed_tds_amount"] = round_money(
            bucket["computed_tds_amount"] + e.computed_tds_amount
        )
        bucket["tally_deducted_tds_amount"] = round_money(
            bucket["tally_deducted_tds_amount"] + e.tally_deducted_tds_amount
        )
        if e.variance_amount > 0:
            bucket["shortfall_amount"] = round_money(bucket["shortfall_amount"] + e.variance_amount)
        if e.deduction_status == TdsDeductionStatus.MISSING_TDS:
            bucket["missing_tds_count"] += 1

    breakdown_json = [
        {
            "section_code": k,
            "invoice_count": b["invoice_count"],
            "taxable_base_amount": f"{b['taxable_base_amount']:.4f}",
            "computed_tds_amount": f"{b['computed_tds_amount']:.4f}",
            "tally_deducted_tds_amount": f"{b['tally_deducted_tds_amount']:.4f}",
            "shortfall_amount": f"{b['shortfall_amount']:.4f}",
            "missing_tds_count": b["missing_tds_count"],
        }
        for k, b in sorted(sec_map.items())
    ]

    summary.financial_year = fy
    summary.payment_due_date = due_date
    summary.total_invoices_scanned = total_scanned
    summary.invoices_with_tds = with_tds
    summary.invoices_missing_tds = missing_tds
    summary.duplicate_invoices_count = dup_count
    summary.total_taxable_base = tot_base
    summary.total_computed_tds = tot_computed
    summary.total_tally_deducted_tds = tot_tally
    summary.total_shortfall_tds = tot_shortfall
    summary.section_breakdown = breakdown_json

    _apply_tally_payment_detection(
        db,
        summary=summary,
        payment_vouchers=payment_vouchers,
        as_of_date=as_of_date,
    )
    return summary


def _apply_tally_payment_detection(
    db: Session,
    *,
    summary: TdsMonthlySummary,
    payment_vouchers: list[TallyVoucher],
    as_of_date: date,
) -> None:
    """Check whether TDS remittance payment is recorded in Tally for this month."""
    tokens = _month_tokens(summary.period_month)
    matched_vouchers: list[tuple[TallyVoucher, Decimal]] = []

    for pv in payment_vouchers:
        tds_amt = _extract_tds_payment_voucher_amount(pv)
        if tds_amt <= 0:
            continue
        narr_low = f"{pv.narration or ''} {pv.voucher_number or ''} {pv.external_reference}".lower()
        explicit_match = any(tok in narr_low for tok in tokens)
        # Fallback: TDS payment posted in month..due+30 window without another period ref
        in_window = (
            summary.payment_due_date + timedelta(days=30)
            >= pv.voucher_date
            >= date(int(summary.period_month[:4]), int(summary.period_month[5:7]), 1)
        )
        has_other_period = bool(
            re.search(r"\b20\d{2}-\d{2}\b", narr_low) and summary.period_month not in narr_low
        )
        if explicit_match or (in_window and not has_other_period):
            matched_vouchers.append((pv, tds_amt))

    tally_paid_sum = round_money(sum((amt for _, amt in matched_vouchers), Decimal("0")))
    if tally_paid_sum > 0 and matched_vouchers:
        latest_pv = max((pv for pv, _ in matched_vouchers), key=lambda p: p.voucher_date)
        summary.payment_recorded_in_tally = True
        summary.matched_tally_payment_voucher_id = latest_pv.id
        summary.payment_date = latest_pv.voucher_date
        summary.total_paid_tds = max(summary.total_paid_tds, tally_paid_sum)
        if not summary.challan_number and latest_pv.voucher_number:
            summary.challan_number = latest_pv.voucher_number

    obligation = max(summary.total_computed_tds, summary.total_tally_deducted_tds)
    if summary.paid_confirmed_at is not None or (
        obligation > 0
        and summary.total_paid_tds >= obligation
        and summary.verification_status == TdsVerificationStatus.VERIFIED
    ):
        summary.payment_status = TdsPaymentStatus.PAID
        _cancel_reminders_on_payment(db, summary_id=summary.id)
    elif summary.payment_recorded_in_tally:
        if obligation > 0 and summary.total_paid_tds < obligation:
            summary.payment_status = TdsPaymentStatus.PARTIALLY_PAID
        else:
            summary.payment_status = TdsPaymentStatus.PAYMENT_RECORDED_TALLY
            if summary.total_paid_tds >= obligation and obligation > 0:
                _cancel_reminders_on_payment(db, summary_id=summary.id)
    elif summary.total_paid_tds > 0 and summary.total_paid_tds < obligation:
        summary.payment_status = TdsPaymentStatus.PARTIALLY_PAID
    elif obligation > 0 and as_of_date > summary.payment_due_date:
        summary.payment_status = TdsPaymentStatus.OVERDUE
    else:
        summary.payment_status = TdsPaymentStatus.UNPAID


def _cancel_reminders_on_payment(db: Session, *, summary_id: uuid.UUID) -> None:
    rems = db.scalars(
        select(TdsPaymentReminder).where(
            TdsPaymentReminder.monthly_summary_id == summary_id,
            TdsPaymentReminder.status == TdsReminderStatus.SCHEDULED,
        )
    ).all()
    for r in rems:
        r.status = TdsReminderStatus.CANCELLED_PAID
        r.stopped_reason = "TDS payment recorded in Tally"


def verify_invoice_entry(
    db: Session,
    *,
    ctx: TenantContext,
    entry_id: uuid.UUID,
    payload: TdsEntryVerifyRequest,
) -> TdsInvoiceEntry:
    """Authorized accountant sign-off or rejection on an invoice TDS evaluation."""
    _require_authorized_accountant_verifier(ctx)
    entry = db.scalar(
        select(TdsInvoiceEntry).where(
            TdsInvoiceEntry.id == entry_id,
            TdsInvoiceEntry.organization_id == ctx.organization_id,
        )
    )
    if entry is None:
        raise NotFoundError("TDS invoice entry not found.")

    entry.verification_status = (
        TdsVerificationStatus.VERIFIED if payload.approve else TdsVerificationStatus.REJECTED
    )
    entry.verified_by_user_id = ctx.user_id
    entry.verified_at = datetime.now(UTC)
    entry.verification_notes = payload.notes

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tds.invoice_verified" if payload.approve else "tds.invoice_rejected",
        resource_type="tds_invoice_entry",
        resource_id=entry.id,
        after_state={"status": entry.verification_status.value, "notes": payload.notes},
    )
    db.commit()
    db.refresh(entry)
    return entry


def verify_monthly_summary(
    db: Session,
    *,
    ctx: TenantContext,
    period_month: str,
    payload: TdsVerifyRequest,
) -> TdsMonthlySummary:
    """Require authorized accountant sign-off before marking monthly TDS obligations paid."""
    _require_authorized_accountant_verifier(ctx)
    summary = db.scalar(
        select(TdsMonthlySummary).where(
            TdsMonthlySummary.organization_id == ctx.organization_id,
            TdsMonthlySummary.period_month == period_month,
        )
    )
    if summary is None:
        raise NotFoundError(f"Monthly TDS working for '{period_month}' not found.")

    if payload.approve and summary.invoices_missing_tds > 0 and not payload.acknowledge_missing_tds:
        raise AppError(
            message=(
                f"{summary.invoices_missing_tds} invoice(s) have missing TDS deductions. "
                "Set acknowledge_missing_tds=true with notes to confirm accountant sign-off."
            ),
            code="TDS_MISSING_DEDUCTIONS_UNACKNOWLEDGED",
            status_code=422,
        )

    now = datetime.now(UTC)
    summary.verification_status = (
        TdsVerificationStatus.VERIFIED if payload.approve else TdsVerificationStatus.REJECTED
    )
    summary.verified_by_user_id = ctx.user_id
    summary.verified_at = now
    summary.verification_notes = payload.notes

    if payload.approve:
        # Cascade verification to non-duplicate entries of the month
        month_entries = db.scalars(
            select(TdsInvoiceEntry).where(
                TdsInvoiceEntry.monthly_summary_id == summary.id,
                TdsInvoiceEntry.verification_status == TdsVerificationStatus.PENDING_VERIFICATION,
            )
        ).all()
        for e in month_entries:
            e.verification_status = TdsVerificationStatus.VERIFIED
            e.verified_by_user_id = ctx.user_id
            e.verified_at = now

        # If full Tally payment was already detected, finalize status to PAID
        obligation = max(summary.total_computed_tds, summary.total_tally_deducted_tds)
        if summary.payment_recorded_in_tally and summary.total_paid_tds >= obligation:
            summary.payment_status = TdsPaymentStatus.PAID
            _cancel_reminders_on_payment(db, summary_id=summary.id)

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tds.monthly_verified" if payload.approve else "tds.monthly_rejected",
        resource_type="tds_monthly_summary",
        resource_id=summary.id,
        after_state={
            "period_month": period_month,
            "verification_status": summary.verification_status.value,
            "payment_status": summary.payment_status.value,
        },
    )
    db.commit()
    db.refresh(summary)
    return summary


def check_tally_payment_for_month(
    db: Session,
    *,
    ctx: TenantContext,
    period_month: str,
    as_of_date: date | None = None,
) -> TdsMonthlySummary:
    """Re-check Tally Payment vouchers for a specific TDS obligation period."""
    summary = db.scalar(
        select(TdsMonthlySummary).where(
            TdsMonthlySummary.organization_id == ctx.organization_id,
            TdsMonthlySummary.period_month == period_month,
        )
    )
    if summary is None:
        raise NotFoundError(f"Monthly TDS summary for '{period_month}' not found.")

    payment_vouchers = list(
        db.scalars(
            select(TallyVoucher).where(
                TallyVoucher.organization_id == ctx.organization_id,
                TallyVoucher.voucher_type == TallyVoucherType.PAYMENT,
            )
        ).all()
    )
    _apply_tally_payment_detection(
        db,
        summary=summary,
        payment_vouchers=payment_vouchers,
        as_of_date=as_of_date or date.today(),
    )
    db.commit()
    db.refresh(summary)
    return summary


def mark_monthly_obligation_paid(
    db: Session,
    *,
    ctx: TenantContext,
    period_month: str,
    payload: TdsMarkPaidRequest,
) -> TdsMonthlySummary:
    """Confirm verified TDS obligation as paid after checking Tally payment or challan proof."""
    _require_authorized_accountant_verifier(ctx)
    summary = check_tally_payment_for_month(db, ctx=ctx, period_month=period_month)

    if summary.verification_status != TdsVerificationStatus.VERIFIED:
        raise AppError(
            message="Authorized accountant verification is required before marking TDS paid.",
            code="TDS_VERIFICATION_REQUIRED",
            status_code=422,
        )

    if payload.tally_payment_voucher_id is not None:
        pv = db.scalar(
            select(TallyVoucher).where(
                TallyVoucher.id == payload.tally_payment_voucher_id,
                TallyVoucher.organization_id == ctx.organization_id,
                TallyVoucher.voucher_type == TallyVoucherType.PAYMENT,
            )
        )
        if pv is None:
            raise NotFoundError("Referenced Tally payment voucher not found.")
        amt = _extract_tds_payment_voucher_amount(pv) or round_money(pv.total_amount)
        summary.payment_recorded_in_tally = True
        summary.matched_tally_payment_voucher_id = pv.id
        summary.total_paid_tds = max(summary.total_paid_tds, amt)
        summary.payment_date = payload.payment_date or pv.voucher_date

    if payload.require_tally_payment_match and not summary.payment_recorded_in_tally:
        raise AppError(
            message="No matching TDS payment voucher detected in Tally yet.",
            code="TALLY_TDS_PAYMENT_NOT_FOUND",
            status_code=422,
        )

    obligation = max(summary.total_computed_tds, summary.total_tally_deducted_tds)
    if payload.paid_amount is not None:
        summary.total_paid_tds = round_money(payload.paid_amount)
    elif summary.total_paid_tds <= 0:
        summary.total_paid_tds = obligation

    if summary.total_paid_tds < obligation:
        raise AppError(
            message=(
                f"Paid TDS amount ({summary.total_paid_tds:.2f}) is less than monthly liability "
                f"({obligation:.2f})."
            ),
            code="TDS_PARTIAL_PAYMENT_ONLY",
            status_code=422,
        )

    summary.challan_number = payload.challan_number or summary.challan_number
    summary.bsr_code = payload.bsr_code or summary.bsr_code
    summary.payment_date = payload.payment_date or summary.payment_date or date.today()
    summary.payment_status = TdsPaymentStatus.PAID
    summary.paid_confirmed_by_user_id = ctx.user_id
    summary.paid_confirmed_at = datetime.now(UTC)

    _cancel_reminders_on_payment(db, summary_id=summary.id)

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tds.obligation_marked_paid",
        resource_type="tds_monthly_summary",
        resource_id=summary.id,
        after_state={
            "period_month": period_month,
            "total_paid_tds": str(summary.total_paid_tds),
            "challan_number": summary.challan_number,
            "payment_recorded_in_tally": summary.payment_recorded_in_tally,
        },
    )
    db.commit()
    db.refresh(summary)
    return summary


def schedule_tds_reminder(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TdsReminderCreate,
) -> TdsPaymentReminder:
    """Schedule Email or WhatsApp Business TDS due-date reminder with deduplication."""
    _require_authorized_accountant_verifier(ctx)
    summary = db.scalar(
        select(TdsMonthlySummary).where(
            TdsMonthlySummary.id == payload.monthly_summary_id,
            TdsMonthlySummary.organization_id == ctx.organization_id,
        )
    )
    if summary is None:
        raise NotFoundError("Monthly TDS summary not found.")
    if summary.payment_status == TdsPaymentStatus.PAID:
        raise AppError("TDS obligation is already marked paid.", status_code=422)

    cfg = db.scalar(
        select(IngestionChannelConfig).where(
            IngestionChannelConfig.organization_id == ctx.organization_id,
            IngestionChannelConfig.channel_type == payload.channel,
            IngestionChannelConfig.is_enabled.is_(True),
        )
    )
    if cfg is None:
        raise AppError(
            f"Channel '{payload.channel.value}' is not enabled for this organization.",
            status_code=422,
        )

    sched_dt = _ensure_tz(payload.scheduled_for or datetime.now(UTC))
    dedup_key = (
        f"tds:{summary.period_month}:{payload.channel.value}:"
        f"{payload.reminder_kind}:{sched_dt.date().isoformat()}:{payload.recipient.strip().lower()}"
    )
    if db.scalar(
        select(TdsPaymentReminder).where(
            TdsPaymentReminder.organization_id == ctx.organization_id,
            TdsPaymentReminder.dedup_key == dedup_key,
        )
    ):
        raise ConflictError(
            "A TDS payment reminder is already scheduled for this date and channel."
        )

    rem = TdsPaymentReminder(
        organization_id=ctx.organization_id,
        monthly_summary_id=summary.id,
        channel=payload.channel,
        recipient=payload.recipient.strip(),
        reminder_kind=payload.reminder_kind,
        scheduled_for=sched_dt,
        dedup_key=dedup_key,
        status=TdsReminderStatus.SCHEDULED,
    )
    db.add(rem)
    db.commit()
    db.refresh(rem)
    return rem


def process_due_tds_reminders(
    db: Session,
    *,
    ctx: TenantContext,
    as_of_time: datetime | None = None,
    delivery_client: ReminderDeliveryClient | None = None,
) -> TdsProcessRemindersResponse:
    """Re-check Tally TDS payments to auto-stop paid reminders, then dispatch due reminders."""
    sync_tds_from_tally(db, ctx=ctx)

    now = _ensure_tz(as_of_time or datetime.now(UTC))
    dispatcher = delivery_client or DefaultReminderDeliveryClient()
    due_rows = list(
        db.scalars(
            select(TdsPaymentReminder)
            .where(
                TdsPaymentReminder.organization_id == ctx.organization_id,
                TdsPaymentReminder.scheduled_for <= now,
            )
            .order_by(TdsPaymentReminder.scheduled_for.asc())
        ).all()
    )

    sent_cnt = 0
    stopped_cnt = 0
    processed: list[TdsPaymentReminder] = []

    for rem in due_rows:
        if rem.status == TdsReminderStatus.CANCELLED_PAID:
            stopped_cnt += 1
            processed.append(rem)
            continue
        if rem.status != TdsReminderStatus.SCHEDULED:
            continue

        summary = db.scalar(
            select(TdsMonthlySummary).where(TdsMonthlySummary.id == rem.monthly_summary_id)
        )
        if summary is None or summary.payment_status in (
            TdsPaymentStatus.PAID,
            TdsPaymentStatus.PAYMENT_RECORDED_TALLY,
        ):
            rem.status = TdsReminderStatus.CANCELLED_PAID
            rem.stopped_reason = "TDS payment recorded in Tally"
            stopped_cnt += 1
            processed.append(rem)
            continue

        cfg = db.scalar(
            select(IngestionChannelConfig).where(
                IngestionChannelConfig.organization_id == ctx.organization_id,
                IngestionChannelConfig.channel_type == rem.channel,
                IngestionChannelConfig.is_enabled.is_(True),
            )
        )
        if cfg is None:
            continue

        liability = max(summary.total_computed_tds, summary.total_tally_deducted_tds)
        body = (
            f"TDS Remittance Reminder ({rem.reminder_kind}): Period {summary.period_month} "
            f"(Due: {summary.payment_due_date.isoformat()}) | "
            f"Computed {summary.total_computed_tds:.2f}, "
            f"Outstanding {max(Decimal('0'), liability - summary.total_paid_tds):.2f}."
        )
        meta = {
            "monthly_summary_id": str(summary.id),
            "period_month": summary.period_month,
            "due_date": summary.payment_due_date.isoformat(),
            "computed_tds": f"{summary.total_computed_tds:.2f}",
        }
        if rem.channel == IngestionChannelType.EMAIL:
            receipt = dispatcher.send_email(
                from_address=cfg.inbox_address or "tax-compliance@finpilot.ai",
                to_address=rem.recipient,
                subject=(
                    f"TDS Payment Reminder: {summary.period_month} "
                    f"(Due {summary.payment_due_date.isoformat()})"
                ),
                body=body,
                metadata=meta,
            )
        else:
            receipt = dispatcher.send_whatsapp(
                phone_number_id=cfg.whatsapp_phone_number_id or "wa-tds",
                to_phone=rem.recipient,
                message=body,
                metadata=meta,
            )

        rem.status = TdsReminderStatus.SENT
        rem.sent_at = now
        rem.delivery_payload = receipt
        create_notification(
            db,
            organization_id=ctx.organization_id,
            recipient_user_id=ctx.user_id,
            event_type="tds.reminder_sent",
            title=f"TDS Reminder sent for {summary.period_month}",
            message=body,
            resource_type="tds_payment_reminder",
            resource_id=rem.id,
        )
        sent_cnt += 1
        processed.append(rem)

    db.commit()
    return TdsProcessRemindersResponse(
        processed_count=len(processed),
        sent_count=sent_cnt,
        stopped_paid_count=stopped_cnt,
        reminders=[TdsReminderResponse.model_validate(r) for r in processed],
    )


def build_tds_dashboard(
    db: Session,
    *,
    ctx: TenantContext,
    period_month: str | None = None,
    as_of_date: date | None = None,
    queued_sync_job_ids: list[uuid.UUID] | None = None,
) -> TdsDashboardResponse:
    """Aggregate rules, monthly TDS workings, invoice summaries, and scheduled reminders."""
    ref_date = as_of_date or date.today()
    rules = list_rules(db, ctx=ctx, active_only=True)

    summary_stmt = select(TdsMonthlySummary).where(
        TdsMonthlySummary.organization_id == ctx.organization_id
    )
    if period_month:
        summary_stmt = summary_stmt.where(TdsMonthlySummary.period_month == period_month)
    summaries = list(db.scalars(summary_stmt.order_by(TdsMonthlySummary.period_month.desc())).all())

    inv_stmt = select(TdsInvoiceEntry).where(TdsInvoiceEntry.organization_id == ctx.organization_id)
    if period_month:
        inv_stmt = inv_stmt.where(TdsInvoiceEntry.period_month == period_month)
    entries = list(
        db.scalars(
            inv_stmt.order_by(
                TdsInvoiceEntry.invoice_date.desc(), TdsInvoiceEntry.invoice_number.asc()
            )
        ).all()
    )

    reminders = list(
        db.scalars(
            select(TdsPaymentReminder)
            .where(TdsPaymentReminder.organization_id == ctx.organization_id)
            .order_by(TdsPaymentReminder.scheduled_for.desc())
        ).all()
    )

    non_dup = [e for e in entries if not e.is_duplicate]
    with_tds = sum(1 for e in non_dup if e.tally_deducted_tds_amount > 0)
    missing_tds = sum(1 for e in non_dup if e.deduction_status == TdsDeductionStatus.MISSING_TDS)
    dup_cnt = sum(1 for e in entries if e.is_duplicate)
    tot_comp = round_money(sum((e.computed_tds_amount for e in non_dup), Decimal("0")))
    tot_tally = round_money(sum((e.tally_deducted_tds_amount for e in non_dup), Decimal("0")))
    tot_short = round_money(
        sum((max(Decimal("0"), e.variance_amount) for e in non_dup), Decimal("0"))
    )

    return TdsDashboardResponse(
        as_of_date=ref_date,
        queued_sync_job_ids=queued_sync_job_ids or [],
        active_rules_count=len(rules),
        total_entries=len(entries),
        invoices_with_tds_count=with_tds,
        invoices_missing_tds_count=missing_tds,
        duplicate_invoices_count=dup_cnt,
        total_computed_tds=tot_comp,
        total_tally_deducted_tds=tot_tally,
        total_shortfall_tds=tot_short,
        monthly_summaries=[TdsMonthlySummaryResponse.model_validate(s) for s in summaries],
        invoices=[TdsInvoiceEntryResponse.model_validate(e) for e in entries],
        reminders=[TdsReminderResponse.model_validate(r) for r in reminders],
    )


def generate_monthly_tds_report_bytes(
    db: Session,
    *,
    ctx: TenantContext,
    period_month: str | None,
    file_format: str,
) -> tuple[bytes, str, str]:
    """Generate Monthly TDS Working & Invoice-wise TDS Summary in Excel (XLSX) or PDF."""
    summary: TdsMonthlySummary | None = None
    if period_month:
        summary = db.scalar(
            select(TdsMonthlySummary).where(
                TdsMonthlySummary.organization_id == ctx.organization_id,
                TdsMonthlySummary.period_month == period_month,
            )
        )
        if summary is None:
            raise NotFoundError(f"No monthly TDS working found for '{period_month}'.")

    inv_stmt = select(TdsInvoiceEntry).where(TdsInvoiceEntry.organization_id == ctx.organization_id)
    if period_month:
        inv_stmt = inv_stmt.where(TdsInvoiceEntry.period_month == period_month)
    entries = list(
        db.scalars(
            inv_stmt.order_by(
                TdsInvoiceEntry.invoice_date.asc(), TdsInvoiceEntry.invoice_number.asc()
            )
        ).all()
    )
    if not entries and summary is None:
        raise NotFoundError("No TDS invoice entries available for report export.")

    org = db.scalar(select(Organization).where(Organization.id == ctx.organization_id))
    org_name = org.name if org else "FinPilot Organization"
    label = period_month or "all_periods"
    fmt = file_format.strip().lower()

    if fmt in ("xlsx", "excel"):
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "TDS Monthly Working"
        ws.append([f"{org_name} - TDS Compliance & Monthly Working Report"])
        ws.append(["Period", label, "Generated On", date.today().isoformat()])
        if summary is not None:
            ws.append(
                [
                    "FY",
                    summary.financial_year,
                    "Payment Due Date",
                    summary.payment_due_date.isoformat(),
                    "Verification",
                    summary.verification_status.value,
                    "Payment Status",
                    summary.payment_status.value,
                ]
            )
            ws.append(
                [
                    "Computed TDS",
                    f"{summary.total_computed_tds:.2f}",
                    "Tally Deducted",
                    f"{summary.total_tally_deducted_tds:.2f}",
                    "Shortfall",
                    f"{summary.total_shortfall_tds:.2f}",
                    "Paid TDS",
                    f"{summary.total_paid_tds:.2f}",
                ]
            )
            ws.append([])
            ws.append(
                [
                    "Section",
                    "Invoices",
                    "Taxable Base",
                    "Computed TDS",
                    "Tally Deducted",
                    "Shortfall",
                    "Missing TDS Count",
                ]
            )
            for row in summary.section_breakdown:
                ws.append(
                    [
                        row["section_code"],
                        row["invoice_count"],
                        row["taxable_base_amount"],
                        row["computed_tds_amount"],
                        row["tally_deducted_tds_amount"],
                        row["shortfall_amount"],
                        row["missing_tds_count"],
                    ]
                )
        ws2 = wb.create_sheet("Invoice TDS Summary")
        ws2.append(
            [
                "Invoice No",
                "Date",
                "Period",
                "Party",
                "PAN",
                "Section",
                "Rule Version",
                "Taxable Base",
                "Rate %",
                "Computed TDS",
                "Tally TDS",
                "Variance",
                "Status",
                "Duplicate",
                "Due Date",
            ]
        )
        for e in entries:
            ws2.append(
                [
                    e.invoice_number,
                    e.invoice_date.isoformat(),
                    e.period_month,
                    e.party_name,
                    e.party_pan or "",
                    e.matched_section_code or "-",
                    f"{e.matched_rule_code or '-'} v{e.matched_rule_version or 0}",
                    f"{e.taxable_base_amount:.2f}",
                    f"{e.applicable_rate_percent:.2f}",
                    f"{e.computed_tds_amount:.2f}",
                    f"{e.tally_deducted_tds_amount:.2f}",
                    f"{e.variance_amount:.2f}",
                    e.deduction_status.value,
                    "YES" if e.is_duplicate else "NO",
                    e.payment_due_date.isoformat(),
                ]
            )

        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return (
            buf.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"tds_report_{label}.xlsx",
        )

    if fmt == "pdf":
        doc = fitz.open()
        page = doc.new_page()
        y = 48
        lines = [
            f"{org_name} - TDS COMPLIANCE & MONTHLY WORKING ({label})",
            "-" * 82,
        ]
        if summary is not None:
            lines.append(
                f"FY: {summary.financial_year} | Due: {summary.payment_due_date.isoformat()} | "
                f"Verified: {summary.verification_status.value} | "
                f"Pay: {summary.payment_status.value}"
            )
            lines.append(
                f"Computed TDS: {summary.total_computed_tds:.2f} | "
                f"Tally Deducted: {summary.total_tally_deducted_tds:.2f} | "
                f"Shortfall: {summary.total_shortfall_tds:.2f} | "
                f"Paid: {summary.total_paid_tds:.2f}"
            )
            lines.append("-" * 82)
            lines.append("SECTION-WISE BREAKDOWN:")
            for row in summary.section_breakdown:
                lines.append(
                    f"Sec {row['section_code']} | Inv {row['invoice_count']} | "
                    f"Base {Decimal(row['taxable_base_amount']):.2f} | "
                    f"CompTDS {Decimal(row['computed_tds_amount']):.2f} | "
                    f"TallyTDS {Decimal(row['tally_deducted_tds_amount']):.2f} | "
                    f"Missing {row['missing_tds_count']}"
                )
            lines.append("-" * 82)

        lines.append("INVOICE-WISE TDS SUMMARY:")
        for e in entries:
            dup_flag = " [DUPLICATE]" if e.is_duplicate else ""
            lines.append(
                f"{e.invoice_number} | {e.invoice_date.isoformat()} | {e.party_name[:20]} | "
                f"{e.matched_section_code or '-'}@{e.applicable_rate_percent:.1f}% | "
                f"Base {e.taxable_base_amount:.2f} | Comp {e.computed_tds_amount:.2f} | "
                f"Tally {e.tally_deducted_tds_amount:.2f} | {e.deduction_status.value}{dup_flag}"
            )

        for ln in lines:
            if y > 785:
                page = doc.new_page()
                y = 48
            page.insert_text((32, y), ln, fontsize=8.5)
            y += 14

        pdf_bytes = bytes(doc.tobytes())
        doc.close()
        return pdf_bytes, "application/pdf", f"tds_report_{label}.pdf"

    raise AppError("Report format must be 'pdf' or 'xlsx'.", status_code=400)
