"""Service layer for GST dataset ingestion, Tally sync, 6-check recon, ITC, notices, & reports."""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol

import openpyxl
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.financial import round_money
from app.core.security import Permission, Role, TenantContext
from app.modules.accounting.automation_service import _resolve_tally_connection
from app.modules.accounting.journal_service import _parse_date_cell, _parse_decimal_cell
from app.modules.accounting.models import EWayBillRecord
from app.modules.audit.service import record_audit_log
from app.modules.gst.models import (
    GstCheckCategory,
    GstDatasetSource,
    GstDiscrepancyType,
    GstDocumentKind,
    GstItcStatus,
    GstNoticeRecord,
    GstNoticeStatus,
    GstReconciliationItem,
    GstReconciliationRun,
    GstReturnRecord,
    GstReviewStatus,
    GstRule,
)
from app.modules.gst.recon_engine import (
    ProposedReconItem,
    evaluate_itc_category,
    reconcile_gstr1_vs_ewb,
    reconcile_gstr1_vs_gstr3b,
    reconcile_invoice_pair_category,
    reconcile_notices_category,
)
from app.modules.gst.rules_engine import (
    classify_tax_head,
    ensure_default_gst_rules,
    extract_notice_details,
    normalize_invoice_number,
    period_distance_months,
    resolve_effective_rule,
)
from app.modules.gst.schemas import (
    GstAccuracyCategoryMetric,
    GstAccuracyReportResponse,
    GstDashboardResponse,
    GstDatasetRowInput,
    GstNoticeResponse,
    GstReconItemResponse,
    GstReconRunResponse,
    GstReviewRequest,
    GstRuleCreate,
    GstRunExecuteRequest,
)
from app.modules.integrations.models import TallyVoucher, TallyVoucherType
from app.modules.organizations.models import Company, Organization

AUTHORIZED_GST_REVIEW_ROLES: frozenset[Role] = frozenset(
    {
        Role.SUPER_ADMIN,
        Role.ORGANIZATION_OWNER,
        Role.ADMINISTRATOR,
        Role.ACCOUNTANT,
        Role.CHECKER,
    }
)
GST_BLOCKED_HINTS = (
    "motor vehicle",
    "car repair",
    "catering",
    "food",
    "club",
    "health insurance",
    "gift",
)


class GstApiProvider(Protocol):
    """Protocol for authorized GSTN/GSP & NIC E-Way Bill API integrations."""

    def fetch_dataset(
        self,
        *,
        source_type: GstDatasetSource,
        return_period: str,
        gstin: str | None,
    ) -> list[dict[str, Any]]: ...


class UnconfiguredGstApiProvider:
    """Default GSP/IRP adapter signalling fallback to JSON/Excel upload when unconfigured."""

    def fetch_dataset(
        self,
        *,
        source_type: GstDatasetSource,
        return_period: str,
        gstin: str | None,
    ) -> list[dict[str, Any]]:
        raise AppError(
            message=(
                f"Authorized GSTN/IRP API credentials are not configured for {source_type.value}. "
                "Use JSON or Excel/CSV upload fallback."
            ),
            code="GST_API_NOT_CONFIGURED",
            status_code=422,
        )


def _require_gst_reviewer(ctx: TenantContext) -> None:
    has_perm = (
        Permission.INVOICES_EDIT in ctx.permissions
        or Permission.INVOICES_APPROVE in ctx.permissions
        or Permission.VOUCHERS_POST in ctx.permissions
    )
    if ctx.role not in AUTHORIZED_GST_REVIEW_ROLES or not has_perm:
        raise ForbiddenError(
            "Authorized accountant/checker permission is required for GST review decisions."
        )


def list_gst_rules(db: Session, *, ctx: TenantContext, active_only: bool = False) -> list[GstRule]:
    ensure_default_gst_rules(
        db, organization_id=ctx.organization_id, created_by_user_id=ctx.user_id
    )
    db.commit()
    stmt = select(GstRule).where(GstRule.organization_id == ctx.organization_id)
    if active_only:
        stmt = stmt.where(GstRule.is_active.is_(True))
    return list(
        db.scalars(
            stmt.order_by(
                GstRule.rule_category.asc(), GstRule.rule_code.asc(), GstRule.version.desc()
            )
        ).all()
    )


def publish_gst_rule_version(db: Session, *, ctx: TenantContext, payload: GstRuleCreate) -> GstRule:
    _require_gst_reviewer(ctx)
    if payload.effective_to is not None and payload.effective_to < payload.effective_from:
        raise AppError("effective_to cannot precede effective_from.", status_code=422)

    ensure_default_gst_rules(
        db, organization_id=ctx.organization_id, created_by_user_id=ctx.user_id
    )
    code = payload.rule_code.strip().upper()
    existing = list(
        db.scalars(
            select(GstRule)
            .where(GstRule.organization_id == ctx.organization_id, GstRule.rule_code == code)
            .order_by(GstRule.version.desc())
        ).all()
    )
    next_ver = (existing[0].version + 1) if existing else 1
    rule = GstRule(
        organization_id=ctx.organization_id,
        rule_code=code,
        rule_category=payload.rule_category.strip().lower(),
        version=next_ver,
        title=payload.title.strip(),
        description=payload.description,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        parameters=payload.parameters,
        is_active=True,
        created_by_user_id=ctx.user_id,
    )
    db.add(rule)
    db.flush()
    for old in existing:
        if old.is_active:
            old.superseded_by_rule_id = rule.id
            if old.effective_to is None and payload.effective_from > old.effective_from:
                old.effective_to = date.fromordinal(payload.effective_from.toordinal() - 1)
            elif payload.effective_from <= old.effective_from:
                old.is_active = False

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="gst.rule_version_published",
        resource_type="gst_rule",
        resource_id=rule.id,
        after_state={"rule_code": rule.rule_code, "version": rule.version},
    )
    db.commit()
    db.refresh(rule)
    return rule


def _make_return_record(
    *,
    organization_id: uuid.UUID,
    source_type: GstDatasetSource,
    row: GstDatasetRowInput,
    ingestion_method: str,
    tally_voucher_id: uuid.UUID | None = None,
    external_key: str | None = None,
    raw_payload: dict[str, Any] | None = None,
) -> GstReturnRecord:
    igst = round_money(row.igst_amount)
    cgst = round_money(row.cgst_amount)
    sgst = round_money(row.sgst_amount)
    cess = round_money(row.cess_amount)
    tot_tax = round_money(igst + cgst + sgst + cess)
    taxable = round_money(row.taxable_value)
    inv_total = round_money(taxable + tot_tax)
    tax_cls = classify_tax_head(igst=igst, cgst=cgst, sgst=sgst)

    return GstReturnRecord(
        organization_id=organization_id,
        tally_voucher_id=tally_voucher_id,
        source_type=source_type,
        doc_kind=row.doc_kind,
        ingestion_method=ingestion_method,
        return_period=row.return_period,
        external_key=external_key
        or f"{source_type.value}:{row.invoice_number}:{uuid.uuid4().hex[:8]}",
        invoice_number=row.invoice_number.strip(),
        normalized_invoice_number=normalize_invoice_number(row.invoice_number),
        invoice_date=row.invoice_date,
        party_name=row.party_name.strip() or "Unspecified Party",
        party_gstin=row.party_gstin.strip().upper() if row.party_gstin else None,
        own_gstin=row.own_gstin.strip().upper() if row.own_gstin else None,
        place_of_supply=row.place_of_supply,
        supply_type=row.supply_type,
        tax_classification=tax_cls,
        taxable_value=taxable,
        igst_amount=igst,
        cgst_amount=cgst,
        sgst_amount=sgst,
        cess_amount=cess,
        total_tax_amount=tot_tax,
        invoice_total=inv_total,
        hsn_code=row.hsn_code,
        ewb_number=row.ewb_number,
        ewb_status=row.ewb_status,
        is_rcm=row.is_rcm,
        itc_available_flag=row.itc_available_flag,
        supplier_filed=row.supplier_filed,
        is_goods_supply=row.is_goods_supply,
        payment_days_elapsed=row.payment_days_elapsed,
        expense_category=row.expense_category,
        raw_payload=raw_payload or {},
    )


def ingest_dataset_rows(
    db: Session,
    *,
    ctx: TenantContext,
    source_type: GstDatasetSource,
    return_period: str,
    rows: list[GstDatasetRowInput],
    ingestion_method: str = "json_upload",
    replace_period_source: bool = False,
) -> list[GstReturnRecord]:
    """Persist normalized GST return/register/EWB rows for the organization."""
    _require_gst_reviewer(ctx)
    if replace_period_source:
        db.execute(
            delete(GstReturnRecord).where(
                GstReturnRecord.organization_id == ctx.organization_id,
                GstReturnRecord.source_type == source_type,
                GstReturnRecord.return_period == return_period,
            )
        )
        db.flush()

    created: list[GstReturnRecord] = []
    for r in rows:
        rec = _make_return_record(
            organization_id=ctx.organization_id,
            source_type=source_type,
            row=r,
            ingestion_method=ingestion_method,
        )
        db.add(rec)
        created.append(rec)

    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="gst.dataset_ingested",
        resource_type="gst_return_record",
        resource_id=created[0].id if created else return_period,
        after_state={
            "source_type": source_type.value,
            "return_period": return_period,
            "count": len(created),
            "method": ingestion_method,
        },
    )
    db.commit()
    for c in created:
        db.refresh(c)
    return created


def _coerce_raw_dict_to_row(
    raw: dict[str, Any], *, default_period: str, source_type: GstDatasetSource
) -> GstDatasetRowInput:
    def _pick(*keys: str) -> Any:
        lower_map = {str(k).strip().lower(): v for k, v in raw.items()}
        for k in keys:
            if k in lower_map and lower_map[k] not in (None, ""):
                return lower_map[k]
        return None

    inv_no = str(
        _pick("invoice_number", "invoice no", "inv_no", "doc_no", "document_number", "ewb_no") or ""
    ).strip()
    if not inv_no and source_type == GstDatasetSource.GSTR3B:
        inv_no = f"GSTR3B-{default_period}"
    if not inv_no:
        raise AppError("Uploaded row is missing invoice_number.", status_code=422)

    dt_raw = _pick("invoice_date", "doc_date", "date", "ewb_date")
    inv_dt, _ = _parse_date_cell(dt_raw)
    if inv_dt is None:
        y, m = map(int, default_period.split("-"))
        inv_dt = date(y, m, 1)

    period = str(_pick("return_period", "period") or default_period).strip()
    if not re.fullmatch(r"\d{4}-\d{2}", period):
        period = default_period

    def _dec(*keys: str) -> Decimal:
        val, _ = _parse_decimal_cell(_pick(*keys))
        return val or Decimal("0.00")

    raw_kind = str(_pick("doc_kind", "document_type", "voucher_type") or "").strip().lower()
    if "credit" in raw_kind or raw_kind == "cdnr":
        doc_kind = GstDocumentKind.CREDIT_NOTE
    elif "debit" in raw_kind:
        doc_kind = GstDocumentKind.DEBIT_NOTE
    elif source_type == GstDatasetSource.GSTR3B:
        doc_kind = GstDocumentKind.RETURN_SUMMARY
    elif source_type == GstDatasetSource.EWAY_BILL:
        doc_kind = GstDocumentKind.EWAY_BILL
    else:
        doc_kind = GstDocumentKind.INVOICE

    return GstDatasetRowInput(
        doc_kind=doc_kind,
        return_period=period,
        invoice_number=inv_no,
        invoice_date=inv_dt,
        party_name=str(
            _pick("party_name", "supplier_name", "customer_name", "party") or "Unspecified Party"
        ),
        party_gstin=(
            str(_pick("party_gstin", "gstin", "ctin", "stin")).strip()
            if _pick("party_gstin", "gstin", "ctin", "stin")
            else None
        ),
        own_gstin=(
            str(_pick("own_gstin", "taxpayer_gstin")).strip()
            if _pick("own_gstin", "taxpayer_gstin")
            else None
        ),
        place_of_supply=(
            str(_pick("place_of_supply", "pos")).strip()
            if _pick("place_of_supply", "pos")
            else None
        ),
        supply_type=str(_pick("supply_type") or "B2B"),
        taxable_value=_dec("taxable_value", "taxable", "txval"),
        igst_amount=_dec("igst_amount", "igst", "iamt"),
        cgst_amount=_dec("cgst_amount", "cgst", "camt"),
        sgst_amount=_dec("sgst_amount", "sgst", "samt"),
        cess_amount=_dec("cess_amount", "cess", "csamt"),
        hsn_code=(
            str(_pick("hsn_code", "hsn", "sac")).strip()
            if _pick("hsn_code", "hsn", "sac")
            else None
        ),
        ewb_number=(
            str(_pick("ewb_number", "eway_bill_no", "ewb_no")).strip()
            if _pick("ewb_number", "eway_bill_no", "ewb_no")
            else None
        ),
        ewb_status=(
            str(_pick("ewb_status", "status")).strip() if _pick("ewb_status", "status") else None
        ),
        is_rcm=str(_pick("is_rcm", "rcm") or "").strip().lower() in ("true", "y", "yes", "1"),
        itc_available_flag=(
            str(_pick("itc_available_flag", "itc_avail", "itc")).strip()
            if _pick("itc_available_flag", "itc_avail", "itc")
            else "Y"
        ),
        supplier_filed=str(_pick("supplier_filed", "filed") or "true").strip().lower()
        not in ("false", "n", "no", "0"),
        is_goods_supply=str(_pick("is_goods_supply", "goods") or "true").strip().lower()
        not in ("false", "n", "no", "0"),
        payment_days_elapsed=int(float(_pick("payment_days_elapsed", "unpaid_days") or 0)),
        expense_category=(
            str(_pick("expense_category", "category", "ledger")).strip()
            if _pick("expense_category", "category", "ledger")
            else None
        ),
    )


def ingest_dataset_file(
    db: Session,
    *,
    ctx: TenantContext,
    source_type: GstDatasetSource,
    return_period: str,
    filename: str,
    file_bytes: bytes,
    replace_period_source: bool = False,
) -> list[GstReturnRecord]:
    """Parse JSON, XLSX, or CSV fallback upload for GSTR-1/2B/3B/EWB/Register."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    raw_dicts: list[dict[str, Any]] = []

    if ext == "json":
        parsed = json.loads(file_bytes.decode("utf-8"))
        if isinstance(parsed, dict):
            raw_dicts = list(parsed.get("records") or parsed.get("invoices") or [parsed])
        elif isinstance(parsed, list):
            raw_dicts = list(parsed)
    elif ext == "csv":
        reader = csv.DictReader(io.StringIO(file_bytes.decode("utf-8-sig")))
        raw_dicts = [dict(r) for r in reader if any(v for v in r.values())]
    elif ext in ("xlsx", "xlsm"):
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        ws = wb.active
        assert ws is not None
        rows_iter = list(ws.iter_rows(values_only=True))
        wb.close()
        if rows_iter:
            headers = [str(h or "").strip() for h in rows_iter[0]]
            for r_vals in rows_iter[1:]:
                if any(v is not None and str(v).strip() != "" for v in r_vals):
                    raw_dicts.append(dict(zip(headers, r_vals, strict=False)))
    else:
        raise AppError(
            "Supported dataset upload formats are .json, .xlsx, and .csv.", status_code=400
        )

    if not raw_dicts:
        raise AppError("Uploaded dataset contains no rows.", status_code=422)

    coerced = [
        _coerce_raw_dict_to_row(d, default_period=return_period, source_type=source_type)
        for d in raw_dicts
    ]
    return ingest_dataset_rows(
        db,
        ctx=ctx,
        source_type=source_type,
        return_period=return_period,
        rows=coerced,
        ingestion_method=f"{ext}_upload",
        replace_period_source=replace_period_source,
    )


def fetch_via_authorized_api(
    db: Session,
    *,
    ctx: TenantContext,
    provider: GstApiProvider,
    return_period: str,
    gstin: str | None,
    sources: list[GstDatasetSource],
) -> dict[str, int]:
    """Pull return data from an authorized GSTN/GSP API provider into GstReturnRecord."""
    _require_gst_reviewer(ctx)
    counts: dict[str, int] = {}
    for src in sources:
        payload_rows = provider.fetch_dataset(
            source_type=src, return_period=return_period, gstin=gstin
        )
        coerced = [
            _coerce_raw_dict_to_row(d, default_period=return_period, source_type=src)
            for d in payload_rows
        ]
        saved = ingest_dataset_rows(
            db,
            ctx=ctx,
            source_type=src,
            return_period=return_period,
            rows=coerced,
            ingestion_method="authorized_api",
            replace_period_source=True,
        )
        counts[src.value] = len(saved)
    return counts


def sync_tally_registers(
    db: Session,
    *,
    ctx: TenantContext,
    own_gstin: str | None = None,
) -> int:
    """Sync Tally Purchase/Sales/Credit/Debit Notes & E-Way Bills into normalized GST tables."""
    vouchers = list(
        db.scalars(
            select(TallyVoucher)
            .where(
                TallyVoucher.organization_id == ctx.organization_id,
                TallyVoucher.voucher_type.in_(
                    [
                        TallyVoucherType.PURCHASE,
                        TallyVoucherType.DEBIT_NOTE,
                        TallyVoucherType.SALES,
                        TallyVoucherType.CREDIT_NOTE,
                    ]
                ),
            )
            .order_by(TallyVoucher.voucher_date.asc(), TallyVoucher.created_at.asc())
        ).all()
    )

    ewb_by_tx_or_inv: dict[str, EWayBillRecord] = {}
    for ewb in db.scalars(
        select(EWayBillRecord).where(EWayBillRecord.organization_id == ctx.organization_id)
    ).all():
        if ewb.linked_invoice_number:
            ewb_by_tx_or_inv[normalize_invoice_number(ewb.linked_invoice_number)] = ewb

    # Refresh only Tally-sourced register entries idempotently
    db.execute(
        delete(GstReturnRecord).where(
            GstReturnRecord.organization_id == ctx.organization_id,
            GstReturnRecord.ingestion_method == "tally_sync",
        )
    )
    db.flush()

    synced = 0
    for v in vouchers:
        inv_no = (v.voucher_number or v.external_reference).strip()
        tax_sum = round_money(
            Decimal(v.cgst_amount) + Decimal(v.sgst_amount) + Decimal(v.igst_amount)
        )
        taxable = round_money(max(Decimal("0"), Decimal(v.total_amount) - tax_sum))

        # Inspect Tally entries for expense ledger category & unpaid/RCM metadata
        exp_ledgers = [
            str(e.get("ledger_name") or "")
            for e in (v.entries or [])
            if e.get("ledger_name")
            and not any(
                t in str(e.get("ledger_name") or "").lower()
                for t in ("cgst", "sgst", "igst", "tds", (v.party_ledger_name or "").lower())
            )
        ]
        narr_low = (v.narration or "").lower()
        cat_str = ", ".join(exp_ledgers) or (v.narration or "")
        cat_low = f"{cat_str} {narr_low}".lower()

        is_purchase_cn = v.voucher_type == TallyVoucherType.CREDIT_NOTE and any(
            tok in cat_low for tok in ("purchase", "raw material", "expense", "itc", "supplier")
        )
        is_purchase_side = (
            v.voucher_type in (TallyVoucherType.PURCHASE, TallyVoucherType.DEBIT_NOTE)
            or is_purchase_cn
        )
        src = GstDatasetSource.TALLY_PURCHASE if is_purchase_side else GstDatasetSource.TALLY_SALES
        if v.voucher_type == TallyVoucherType.CREDIT_NOTE:
            doc_kind = GstDocumentKind.CREDIT_NOTE
        elif v.voucher_type == TallyVoucherType.DEBIT_NOTE:
            doc_kind = GstDocumentKind.DEBIT_NOTE
        else:
            doc_kind = GstDocumentKind.INVOICE

        is_rcm = "rcm" in narr_low or "reverse charge" in narr_low
        days_m = re.search(r"unpaid[_\s:-]*days\s*[:=]\s*(\d+)", narr_low)
        unpaid_days = int(days_m.group(1)) if days_m else 0
        hsn_m = re.search(r"\bhsn\s*[:#-]?\s*([0-9]{4,8})\b", narr_low)
        ewb_rec = ewb_by_tx_or_inv.get(normalize_invoice_number(inv_no))

        row = GstDatasetRowInput(
            doc_kind=doc_kind,
            return_period=v.voucher_date.strftime("%Y-%m"),
            invoice_number=inv_no,
            invoice_date=v.voucher_date,
            party_name=v.party_ledger_name or "Unspecified Party",
            party_gstin=v.party_gstin,
            own_gstin=own_gstin,
            place_of_supply=v.place_of_supply,
            taxable_value=taxable,
            igst_amount=Decimal(v.igst_amount),
            cgst_amount=Decimal(v.cgst_amount),
            sgst_amount=Decimal(v.sgst_amount),
            hsn_code=hsn_m.group(1) if hsn_m else None,
            ewb_number=ewb_rec.ewb_number if ewb_rec else None,
            is_rcm=is_rcm,
            is_goods_supply=not any(
                s in narr_low for s in ("consultancy", "audit", "service only")
            ),
            payment_days_elapsed=unpaid_days,
            expense_category=cat_str[:250] if cat_str else None,
        )
        rec = _make_return_record(
            organization_id=ctx.organization_id,
            source_type=src,
            row=row,
            ingestion_method="tally_sync",
            tally_voucher_id=v.id,
            external_key=v.external_reference,
        )
        db.add(rec)
        synced += 1

    db.flush()
    return synced


def run_gst_reconciliation(
    db: Session,
    *,
    ctx: TenantContext,
    payload: GstRunExecuteRequest,
) -> GstReconciliationRun:
    """Execute all 6 GST reconciliation checks with effective-dated rules (pending review)."""
    _require_gst_reviewer(ctx)
    as_of = payload.as_of_date or date.today()
    rules = ensure_default_gst_rules(
        db, organization_id=ctx.organization_id, created_by_user_id=ctx.user_id
    )
    tol_rule = resolve_effective_rule(rules, category="tolerance", as_of_date=as_of)
    itc_rule = resolve_effective_rule(rules, category="itc_eligibility", as_of_date=as_of)
    ewb_rule = resolve_effective_rule(rules, category="ewb_threshold", as_of_date=as_of)

    company = db.scalar(
        select(Company).where(
            Company.organization_id == ctx.organization_id, Company.is_active.is_(True)
        )
    )
    own_gstin = (
        payload.own_gstin.strip().upper()
        if payload.own_gstin
        else (company.tax_id.strip().upper() if company and company.tax_id else None)
    )
    if payload.sync_from_tally:
        _resolve_tally_connection(
            db, organization_id=ctx.organization_id, requested_conn_id=payload.tally_connection_id
        )
        sync_tally_registers(db, ctx=ctx, own_gstin=own_gstin)

    all_records = list(
        db.scalars(
            select(GstReturnRecord)
            .where(GstReturnRecord.organization_id == ctx.organization_id)
            .order_by(GstReturnRecord.invoice_date.asc(), GstReturnRecord.created_at.asc())
        ).all()
    )
    tol_params = (tol_rule.parameters if tol_rule else {}) or {}
    timing_win = int(tol_params.get("cross_period_timing_months", 2))

    def _window(src: GstDatasetSource) -> list[GstReturnRecord]:
        return [
            r
            for r in all_records
            if r.source_type == src
            and period_distance_months(r.return_period, payload.return_period) <= timing_win
        ]

    tally_pur = _window(GstDatasetSource.TALLY_PURCHASE)
    gstr2b = _window(GstDatasetSource.GSTR2B)
    tally_sal = _window(GstDatasetSource.TALLY_SALES)
    gstr1 = _window(GstDatasetSource.GSTR1)
    gstr3b = [
        r
        for r in all_records
        if r.source_type == GstDatasetSource.GSTR3B and r.return_period == payload.return_period
    ]
    ewbs = _window(GstDatasetSource.EWAY_BILL)

    # Check 1: Purchase Register vs GSTR-2B
    items_1, pur_match_lookup = reconcile_invoice_pair_category(
        category=GstCheckCategory.PURCHASE_VS_2B,
        book_records=tally_pur,
        portal_records=gstr2b,
        return_period=payload.return_period,
        tol_rule=tol_rule,
    )
    # Check 2: Sales Register vs GSTR-1
    items_2, _ = reconcile_invoice_pair_category(
        category=GstCheckCategory.SALES_VS_1,
        book_records=tally_sal,
        portal_records=gstr1,
        return_period=payload.return_period,
        tol_rule=tol_rule,
    )
    # Check 3: GSTR-1 vs GSTR-3B
    items_3 = reconcile_gstr1_vs_gstr3b(
        gstr1_records=gstr1,
        gstr3b_records=gstr3b,
        return_period=payload.return_period,
        tol_rule=tol_rule,
    )
    # Check 4: GSTR-1 vs E-Way Bill
    items_4 = reconcile_gstr1_vs_ewb(
        gstr1_records=gstr1,
        ewb_records=ewbs,
        return_period=payload.return_period,
        ewb_rule=ewb_rule,
    )
    # Check 5: ITC Eligibility & Reversal
    items_5 = evaluate_itc_category(
        purchase_records=tally_pur,
        match_lookup=pur_match_lookup,
        return_period=payload.return_period,
        itc_rule=itc_rule,
        as_of_date=as_of,
    )
    # Check 6: GST Notice Management
    notices = list(
        db.scalars(
            select(GstNoticeRecord).where(GstNoticeRecord.organization_id == ctx.organization_id)
        ).all()
    )
    items_6 = reconcile_notices_category(
        notices=notices,
        prior_items=items_1 + items_2 + items_3 + items_4 + items_5,
        return_period=payload.return_period,
        own_gstin=own_gstin,
    )

    all_proposed: list[ProposedReconItem] = (
        items_1 + items_2 + items_3 + items_4 + items_5 + items_6
    )

    matched_cnt = sum(1 for i in all_proposed if i.discrepancy_type == GstDiscrepancyType.MATCHED)
    total_cnt = len(all_proposed)
    exc_cnt = total_cnt - matched_cnt
    acc_pct = (
        round((Decimal(matched_cnt) / Decimal(total_cnt)) * Decimal("100"), 2)
        if total_cnt > 0
        else Decimal("100.00")
    )

    itc_claimed_books = round_money(
        sum((max(Decimal("0"), i.book_tax_amount) for i in items_5), Decimal("0"))
    )
    itc_eligible = round_money(sum((i.eligible_itc_amount for i in items_5), Decimal("0")))
    itc_ineligible = round_money(sum((i.ineligible_itc_amount for i in items_5), Decimal("0")))
    itc_reversal = round_money(sum((i.itc_reversal_amount for i in items_5), Decimal("0")))
    tot_tax_var = round_money(sum((abs(i.tax_variance) for i in all_proposed), Decimal("0")))

    cat_summary: dict[str, Any] = {}
    for cat in GstCheckCategory:
        c_items = [i for i in all_proposed if i.check_category == cat]
        c_match = sum(1 for i in c_items if i.discrepancy_type == GstDiscrepancyType.MATCHED)
        cat_summary[cat.value] = {
            "total": len(c_items),
            "matched": c_match,
            "exceptions": len(c_items) - c_match,
        }

    run = GstReconciliationRun(
        organization_id=ctx.organization_id,
        company_id=company.id if company else None,
        return_period=payload.return_period,
        as_of_date=as_of,
        executed_by_user_id=ctx.user_id,
        total_items_checked=total_cnt,
        matched_count=matched_cnt,
        exception_count=exc_cnt,
        match_accuracy_percent=acc_pct,
        total_itc_claimed_books=itc_claimed_books,
        total_itc_eligible=itc_eligible,
        total_itc_ineligible=itc_ineligible,
        total_itc_reversal_required=itc_reversal,
        total_tax_variance=tot_tax_var,
        summary_metrics=cat_summary,
        rule_versions_used={
            r.rule_code: f"v{r.version}" for r in (tol_rule, itc_rule, ewb_rule) if r is not None
        },
        review_status=GstReviewStatus.PENDING_REVIEW,
    )
    db.add(run)
    db.flush()

    for p in all_proposed:
        db.add(
            GstReconciliationItem(
                organization_id=ctx.organization_id,
                run_id=run.id,
                check_category=p.check_category,
                discrepancy_type=p.discrepancy_type,
                discrepancy_flags=p.discrepancy_flags,
                primary_record_id=p.primary_record_id,
                counterparty_record_id=p.counterparty_record_id,
                invoice_number=p.invoice_number,
                invoice_date=p.invoice_date,
                return_period=p.return_period,
                counterparty_return_period=p.counterparty_return_period,
                is_timing_difference=p.is_timing_difference,
                is_credit_note=p.is_credit_note,
                party_name=p.party_name,
                book_gstin=p.book_gstin,
                portal_gstin=p.portal_gstin,
                book_taxable_value=p.book_taxable_value,
                portal_taxable_value=p.portal_taxable_value,
                taxable_variance=p.taxable_variance,
                book_tax_amount=p.book_tax_amount,
                portal_tax_amount=p.portal_tax_amount,
                tax_variance=p.tax_variance,
                book_tax_classification=p.book_tax_classification,
                portal_tax_classification=p.portal_tax_classification,
                itc_status=p.itc_status,
                eligible_itc_amount=p.eligible_itc_amount,
                ineligible_itc_amount=p.ineligible_itc_amount,
                itc_reversal_amount=p.itc_reversal_amount,
                supporting_calculation=p.supporting_calculation,
                explanation=p.explanation,
            )
        )

    for notice in notices:
        if notice.tax_period == payload.return_period:
            notice.reconciliation_run_id = run.id
            notice.discrepancy_summary = [
                {
                    "check_category": i.check_category.value,
                    "invoice_number": i.invoice_number,
                    "discrepancy": i.discrepancy_type.value,
                    "tax_variance": str(i.tax_variance),
                    "explanation": i.explanation,
                }
                for i in (items_1 + items_2 + items_3 + items_4 + items_5)
                if i.discrepancy_type != GstDiscrepancyType.MATCHED
            ][:25]
            notice.supporting_working_papers = {
                "run_id": str(run.id),
                "return_period": payload.return_period,
                "itc_eligible": str(itc_eligible),
                "itc_ineligible": str(itc_ineligible),
                "itc_reversal_required": str(itc_reversal),
                "total_tax_variance": str(tot_tax_var),
                "recommended_reply_stance": (
                    "Manual accountant review required before filing DRC-03 or portal reply."
                ),
            }
            if notice.status == GstNoticeStatus.EXTRACTED:
                notice.status = GstNoticeStatus.WORKING_PREPARED

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="gst.reconciliation_executed",
        resource_type="gst_recon_run",
        resource_id=run.id,
        after_state={
            "return_period": payload.return_period,
            "total": total_cnt,
            "matched": matched_cnt,
            "exceptions": exc_cnt,
        },
    )
    db.commit()
    db.refresh(run)
    return run


def review_recon_run(
    db: Session,
    *,
    ctx: TenantContext,
    run_id: uuid.UUID,
    payload: GstReviewRequest,
) -> GstReconciliationRun:
    """Require authorized accountant review on final GST reconciliation conclusions."""
    _require_gst_reviewer(ctx)
    run = db.scalar(
        select(GstReconciliationRun).where(
            GstReconciliationRun.id == run_id,
            GstReconciliationRun.organization_id == ctx.organization_id,
        )
    )
    if run is None:
        raise NotFoundError("GST reconciliation run not found.")

    now = datetime.now(UTC)
    run.review_status = GstReviewStatus.APPROVED if payload.approve else GstReviewStatus.REJECTED
    run.reviewed_by_user_id = ctx.user_id
    run.reviewed_at = now
    run.review_notes = payload.notes

    if payload.approve:
        items = db.scalars(
            select(GstReconciliationItem).where(
                GstReconciliationItem.run_id == run.id,
                GstReconciliationItem.accountant_decision == GstReviewStatus.PENDING_REVIEW,
            )
        ).all()
        for item in items:
            item.accountant_decision = GstReviewStatus.APPROVED

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="gst.reconciliation_reviewed",
        resource_type="gst_recon_run",
        resource_id=run.id,
        after_state={"review_status": run.review_status.value, "notes": payload.notes},
    )
    db.commit()
    db.refresh(run)
    return run


def review_recon_item(
    db: Session,
    *,
    ctx: TenantContext,
    item_id: uuid.UUID,
    payload: GstReviewRequest,
) -> GstReconciliationItem:
    _require_gst_reviewer(ctx)
    item = db.scalar(
        select(GstReconciliationItem).where(
            GstReconciliationItem.id == item_id,
            GstReconciliationItem.organization_id == ctx.organization_id,
        )
    )
    if item is None:
        raise NotFoundError("GST reconciliation item not found.")

    item.accountant_decision = (
        GstReviewStatus.APPROVED if payload.approve else GstReviewStatus.REJECTED
    )
    item.accountant_notes = payload.notes
    db.commit()
    db.refresh(item)
    return item


def upload_gst_notice(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    file_bytes: bytes,
) -> GstNoticeRecord:
    """Upload PDF/TXT GST notice, extract fields, map discrepancies, & prep working papers."""
    _require_gst_reviewer(ctx)
    if not file_bytes:
        raise AppError("Uploaded notice file is empty.", status_code=400)

    today = date.today()
    rules = ensure_default_gst_rules(
        db, organization_id=ctx.organization_id, created_by_user_id=ctx.user_id
    )
    sla_rule = resolve_effective_rule(rules, category="notice_sla", as_of_date=today)
    details = extract_notice_details(
        file_bytes=file_bytes, filename=filename, sla_rule=sla_rule, today=today
    )

    latest_run = db.scalar(
        select(GstReconciliationRun)
        .where(
            GstReconciliationRun.organization_id == ctx.organization_id,
            GstReconciliationRun.return_period == details["tax_period"],
        )
        .order_by(GstReconciliationRun.created_at.desc())
    )
    discrepancies: list[dict[str, Any]] = []
    working_papers: dict[str, Any] = {
        "extracted_period": details["tax_period"],
        "sla_rule_version": f"{sla_rule.rule_code} v{sla_rule.version}" if sla_rule else "v1",
        "auto_submit_disabled": True,
    }
    status_val = GstNoticeStatus.EXTRACTED

    if latest_run is not None:
        exc_items = list(
            db.scalars(
                select(GstReconciliationItem).where(
                    GstReconciliationItem.run_id == latest_run.id,
                    GstReconciliationItem.discrepancy_type != GstDiscrepancyType.MATCHED,
                )
            ).all()
        )
        discrepancies = [
            {
                "check_category": i.check_category.value,
                "invoice_number": i.invoice_number,
                "discrepancy": i.discrepancy_type.value,
                "tax_variance": str(i.tax_variance),
                "explanation": i.explanation,
            }
            for i in exc_items[:25]
        ]
        working_papers.update(
            {
                "linked_run_id": str(latest_run.id),
                "exception_count": len(exc_items),
                "itc_ineligible": str(latest_run.total_itc_ineligible),
                "itc_reversal_required": str(latest_run.total_itc_reversal_required),
                "total_tax_variance": str(latest_run.total_tax_variance),
            }
        )
        status_val = GstNoticeStatus.WORKING_PREPARED

    notice = GstNoticeRecord(
        organization_id=ctx.organization_id,
        reconciliation_run_id=latest_run.id if latest_run else None,
        uploaded_by_user_id=ctx.user_id,
        filename=filename,
        notice_number=str(details["notice_number"]),
        notice_type=str(details["notice_type"]),
        section_invoked=details["section_invoked"],
        gstin=details["gstin"],
        tax_period=details["tax_period"],
        issue_date=details["issue_date"],
        response_due_date=details["response_due_date"],
        demanded_tax_amount=details["demanded_tax_amount"],
        demanded_interest_amount=details["demanded_interest_amount"],
        demanded_penalty_amount=details["demanded_penalty_amount"],
        extracted_details={
            k: v.isoformat() if isinstance(v, date) else (str(v) if isinstance(v, Decimal) else v)
            for k, v in details.items()
        },
        discrepancy_summary=discrepancies,
        supporting_working_papers=working_papers,
        status=status_val,
    )
    db.add(notice)
    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="gst.notice_uploaded",
        resource_type="gst_notice",
        resource_id=notice.id,
        after_state={
            "notice_number": notice.notice_number,
            "notice_type": notice.notice_type,
            "due_date": notice.response_due_date.isoformat(),
        },
    )
    db.commit()
    db.refresh(notice)
    return notice


def review_gst_notice(
    db: Session,
    *,
    ctx: TenantContext,
    notice_id: uuid.UUID,
    payload: GstReviewRequest,
) -> GstNoticeRecord:
    _require_gst_reviewer(ctx)
    notice = db.scalar(
        select(GstNoticeRecord).where(
            GstNoticeRecord.id == notice_id,
            GstNoticeRecord.organization_id == ctx.organization_id,
        )
    )
    if notice is None:
        raise NotFoundError("GST notice not found.")

    notice.status = GstNoticeStatus.APPROVED if payload.approve else GstNoticeStatus.REJECTED
    notice.reviewed_by_user_id = ctx.user_id
    notice.reviewed_at = datetime.now(UTC)
    notice.review_notes = payload.notes

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="gst.notice_reviewed",
        resource_type="gst_notice",
        resource_id=notice.id,
        after_state={"status": notice.status.value, "notes": payload.notes},
    )
    db.commit()
    db.refresh(notice)
    return notice


def build_accuracy_report(
    db: Session, *, ctx: TenantContext, run_id: uuid.UUID
) -> GstAccuracyReportResponse:
    run = db.scalar(
        select(GstReconciliationRun).where(
            GstReconciliationRun.id == run_id,
            GstReconciliationRun.organization_id == ctx.organization_id,
        )
    )
    if run is None:
        raise NotFoundError("GST reconciliation run not found.")

    items = list(
        db.scalars(
            select(GstReconciliationItem).where(GstReconciliationItem.run_id == run.id)
        ).all()
    )
    metrics: list[GstAccuracyCategoryMetric] = []
    for cat in GstCheckCategory:
        c_items = [i for i in items if i.check_category == cat]
        total = len(c_items)
        matched = sum(1 for i in c_items if i.discrepancy_type == GstDiscrepancyType.MATCHED)
        acc = (
            round((Decimal(matched) / Decimal(total)) * Decimal("100"), 2)
            if total > 0
            else Decimal("100.00")
        )
        metrics.append(
            GstAccuracyCategoryMetric(
                check_category=cat,
                total_checked=total,
                matched_count=matched,
                exception_count=total - matched,
                match_accuracy_percent=acc,
                missing_count=sum(
                    1
                    for i in c_items
                    if GstDiscrepancyType.MISSING_INVOICE.value in (i.discrepancy_flags or [])
                    or i.discrepancy_type == GstDiscrepancyType.MISSING_INVOICE
                ),
                duplicate_count=sum(
                    1
                    for i in c_items
                    if GstDiscrepancyType.DUPLICATE_INVOICE.value in (i.discrepancy_flags or [])
                    or i.discrepancy_type == GstDiscrepancyType.DUPLICATE_INVOICE
                ),
                gstin_mismatch_count=sum(
                    1
                    for i in c_items
                    if GstDiscrepancyType.GSTIN_MISMATCH.value in (i.discrepancy_flags or [])
                ),
                taxable_diff_count=sum(
                    1
                    for i in c_items
                    if GstDiscrepancyType.TAXABLE_VALUE_DIFF.value in (i.discrepancy_flags or [])
                ),
                tax_diff_count=sum(
                    1
                    for i in c_items
                    if GstDiscrepancyType.TAX_AMOUNT_DIFF.value in (i.discrepancy_flags or [])
                ),
                classification_mismatch_count=sum(
                    1
                    for i in c_items
                    if GstDiscrepancyType.TAX_CLASSIFICATION_MISMATCH.value
                    in (i.discrepancy_flags or [])
                ),
                unmatched_count=sum(
                    1
                    for i in c_items
                    if GstDiscrepancyType.UNMATCHED_RECORD.value in (i.discrepancy_flags or [])
                    or i.discrepancy_type == GstDiscrepancyType.UNMATCHED_RECORD
                ),
                timing_difference_count=sum(1 for i in c_items if i.is_timing_difference),
                total_tax_variance=round_money(
                    sum((abs(i.tax_variance) for i in c_items), Decimal("0"))
                ),
            )
        )

    itc_items = [i for i in items if i.check_category == GstCheckCategory.ITC_ELIGIBILITY]
    return GstAccuracyReportResponse(
        run=GstReconRunResponse.model_validate(run),
        categories=metrics,
        itc_summary={
            "total_itc_claimed_books": str(run.total_itc_claimed_books),
            "total_itc_eligible": str(run.total_itc_eligible),
            "total_itc_ineligible": str(run.total_itc_ineligible),
            "total_itc_reversal_required": str(run.total_itc_reversal_required),
            "eligible_count": sum(1 for i in itc_items if i.itc_status == GstItcStatus.ELIGIBLE),
            "blocked_count": sum(
                1 for i in itc_items if i.itc_status == GstItcStatus.INELIGIBLE_BLOCKED
            ),
            "deferred_count": sum(
                1 for i in itc_items if i.itc_status == GstItcStatus.DEFERRED_NOT_IN_2B
            ),
            "reversal_count": sum(
                1
                for i in itc_items
                if i.itc_status in (GstItcStatus.REVERSAL_REQUIRED, GstItcStatus.PARTIAL_ELIGIBLE)
            ),
        },
    )


def build_gst_dashboard(
    db: Session,
    *,
    ctx: TenantContext,
    return_period: str | None = None,
) -> GstDashboardResponse:
    rules = list_gst_rules(db, ctx=ctx, active_only=True)
    recs = list(
        db.scalars(
            select(GstReturnRecord).where(GstReturnRecord.organization_id == ctx.organization_id)
        ).all()
    )
    counts: dict[str, int] = {s.value: 0 for s in GstDatasetSource}
    for r in recs:
        if return_period is None or r.return_period == return_period:
            counts[r.source_type.value] = counts.get(r.source_type.value, 0) + 1

    run_stmt = select(GstReconciliationRun).where(
        GstReconciliationRun.organization_id == ctx.organization_id
    )
    if return_period:
        run_stmt = run_stmt.where(GstReconciliationRun.return_period == return_period)
    runs = list(db.scalars(run_stmt.order_by(GstReconciliationRun.created_at.desc())).all())
    latest = runs[0] if runs else None

    items: list[GstReconciliationItem] = []
    if latest is not None:
        items = list(
            db.scalars(
                select(GstReconciliationItem)
                .where(GstReconciliationItem.run_id == latest.id)
                .order_by(
                    GstReconciliationItem.check_category.asc(),
                    GstReconciliationItem.invoice_number.asc(),
                )
            ).all()
        )

    notices = list(
        db.scalars(
            select(GstNoticeRecord)
            .where(GstNoticeRecord.organization_id == ctx.organization_id)
            .order_by(GstNoticeRecord.response_due_date.asc(), GstNoticeRecord.created_at.desc())
        ).all()
    )

    return GstDashboardResponse(
        active_rules_count=len(rules),
        dataset_counts=counts,
        latest_run=GstReconRunResponse.model_validate(latest) if latest else None,
        runs=[GstReconRunResponse.model_validate(r) for r in runs],
        items=[GstReconItemResponse.model_validate(i) for i in items],
        notices=[GstNoticeResponse.model_validate(n) for n in notices],
    )


def export_gst_report_bytes(
    db: Session,
    *,
    ctx: TenantContext,
    run_id: uuid.UUID,
    file_format: str,
) -> tuple[bytes, str, str]:
    """Export Reconciliation Statements, Exceptions, Variance, ITC, Notice Papers, & Accuracy."""
    acc = build_accuracy_report(db, ctx=ctx, run_id=run_id)
    run = acc.run
    items = list(
        db.scalars(
            select(GstReconciliationItem)
            .where(
                GstReconciliationItem.run_id == run_id,
                GstReconciliationItem.organization_id == ctx.organization_id,
            )
            .order_by(
                GstReconciliationItem.check_category.asc(),
                GstReconciliationItem.invoice_number.asc(),
            )
        ).all()
    )
    notices = list(
        db.scalars(
            select(GstNoticeRecord).where(
                GstNoticeRecord.organization_id == ctx.organization_id,
                GstNoticeRecord.tax_period == run.return_period,
            )
        ).all()
    )
    org = db.scalar(select(Organization).where(Organization.id == ctx.organization_id))
    org_name = org.name if org else "FinPilot Organization"
    fmt = file_format.strip().lower()

    if fmt in ("xlsx", "excel"):
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "Accuracy Summary"
        ws.append([f"{org_name} - GST Reconciliation & Accuracy Report ({run.return_period})"])
        ws.append(
            [
                "Run ID",
                str(run.id),
                "Review Status",
                run.review_status.value,
                "Match Accuracy %",
                f"{run.match_accuracy_percent:.2f}%",
            ]
        )
        ws.append([acc.non_auto_submission_notice])
        ws.append([])
        ws.append(
            [
                "Category",
                "Checked",
                "Matched",
                "Exceptions",
                "Accuracy %",
                "Missing",
                "Duplicate",
                "GSTIN Mismatch",
                "Taxable Diff",
                "Tax Diff",
                "Class Mismatch",
                "Timing Diff",
                "Tax Variance",
            ]
        )
        for c in acc.categories:
            ws.append(
                [
                    c.check_category.value,
                    c.total_checked,
                    c.matched_count,
                    c.exception_count,
                    f"{c.match_accuracy_percent:.2f}%",
                    c.missing_count,
                    c.duplicate_count,
                    c.gstin_mismatch_count,
                    c.taxable_diff_count,
                    c.tax_diff_count,
                    c.classification_mismatch_count,
                    c.timing_difference_count,
                    f"{c.total_tax_variance:.2f}",
                ]
            )

        ws_stmt = wb.create_sheet("Recon Statements")
        ws_stmt.append(
            [
                "Category",
                "Invoice No",
                "Party",
                "Status",
                "Flags",
                "Book Taxable",
                "Portal Taxable",
                "Book Tax",
                "Portal Tax",
                "Tax Variance",
                "Timing Diff",
                "Explanation",
            ]
        )
        for i in items:
            ws_stmt.append(
                [
                    i.check_category.value,
                    i.invoice_number,
                    i.party_name or "",
                    i.discrepancy_type.value,
                    ", ".join(i.discrepancy_flags or []),
                    f"{i.book_taxable_value:.2f}",
                    f"{i.portal_taxable_value:.2f}",
                    f"{i.book_tax_amount:.2f}",
                    f"{i.portal_tax_amount:.2f}",
                    f"{i.tax_variance:.2f}",
                    "YES" if i.is_timing_difference else "NO",
                    i.explanation,
                ]
            )

        ws_exc = wb.create_sheet("Exceptions & Variance")
        ws_exc.append(
            [
                "Category",
                "Invoice No",
                "Discrepancy",
                "Book GSTIN",
                "Portal GSTIN",
                "Taxable Var",
                "Tax Var",
                "Supporting Calculation",
            ]
        )
        for i in items:
            if i.discrepancy_type != GstDiscrepancyType.MATCHED:
                ws_exc.append(
                    [
                        i.check_category.value,
                        i.invoice_number,
                        i.discrepancy_type.value,
                        i.book_gstin or "",
                        i.portal_gstin or "",
                        f"{i.taxable_variance:.2f}",
                        f"{i.tax_variance:.2f}",
                        json.dumps(i.supporting_calculation),
                    ]
                )

        ws_itc = wb.create_sheet("ITC Eligibility Report")
        ws_itc.append(
            [
                "Invoice No",
                "Supplier",
                "Books Tax",
                "Eligible ITC",
                "Ineligible ITC",
                "Reversal Required",
                "ITC Status",
                "Reason",
            ]
        )
        for i in items:
            if i.check_category == GstCheckCategory.ITC_ELIGIBILITY:
                ws_itc.append(
                    [
                        i.invoice_number,
                        i.party_name or "",
                        f"{i.book_tax_amount:.2f}",
                        f"{i.eligible_itc_amount:.2f}",
                        f"{i.ineligible_itc_amount:.2f}",
                        f"{i.itc_reversal_amount:.2f}",
                        i.itc_status.value,
                        i.explanation,
                    ]
                )

        if notices:
            ws_n = wb.create_sheet("GST Notice Working")
            ws_n.append(
                [
                    "Notice No",
                    "Type",
                    "Section",
                    "Due Date",
                    "Demanded Tax",
                    "Interest",
                    "Penalty",
                    "Status",
                ]
            )
            for n in notices:
                ws_n.append(
                    [
                        n.notice_number,
                        n.notice_type,
                        n.section_invoked or "",
                        n.response_due_date.isoformat(),
                        f"{n.demanded_tax_amount:.2f}",
                        f"{n.demanded_interest_amount:.2f}",
                        f"{n.demanded_penalty_amount:.2f}",
                        n.status.value,
                    ]
                )

        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return (
            buf.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"gst_reconciliation_{run.return_period}.xlsx",
        )

    if fmt == "pdf":
        import pymupdf as fitz

        doc = fitz.open()
        page = doc.new_page()
        y = 48
        lines = [
            f"{org_name} - GST RECONCILIATION & ACCURACY REPORT ({run.return_period})",
            (
                f"Review Status: {run.review_status.value} | "
                f"Accuracy: {run.match_accuracy_percent:.2f}%"
            ),
            (
                f"ITC Claimed: {run.total_itc_claimed_books:.2f} | "
                f"Eligible: {run.total_itc_eligible:.2f} | "
                f"Ineligible: {run.total_itc_ineligible:.2f} | "
                f"Reversal: {run.total_itc_reversal_required:.2f}"
            ),
            "-" * 82,
        ]
        for c in acc.categories:
            lines.append(
                f"{c.check_category.value}: Checked {c.total_checked} | Match {c.matched_count} | "
                f"Exc {c.exception_count} | Acc {c.match_accuracy_percent:.1f}% | "
                f"Var {c.total_tax_variance:.2f}"
            )
        lines.append("-" * 82)
        lines.append("EXCEPTIONS & SUPPORTING CALCULATIONS:")
        for i in items:
            if i.discrepancy_type != GstDiscrepancyType.MATCHED:
                lines.append(
                    f"[{i.check_category.value}] {i.invoice_number} | {i.discrepancy_type.value} | "
                    f"Var {i.tax_variance:.2f} | {i.explanation[:70]}"
                )

        for ln in lines:
            if y > 785:
                page = doc.new_page()
                y = 48
            page.insert_text((32, y), ln, fontsize=8.5)
            y += 14
        pdf_bytes = bytes(doc.tobytes())
        doc.close()
        return pdf_bytes, "application/pdf", f"gst_reconciliation_{run.return_period}.pdf"

    raise AppError("Report format must be 'pdf' or 'xlsx'.", status_code=400)
