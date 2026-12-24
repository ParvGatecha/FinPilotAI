"""Versioned GST business rules, deterministic tax classification, ITC rules, and notice parser."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pymupdf as fitz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.financial import round_money
from app.modules.gst.models import GstDiscrepancyType, GstItcStatus, GstReturnRecord, GstRule

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")
GSTIN_SEARCH_REGEX = re.compile(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z])\b", re.I)

NOTICE_PATTERNS = {
    "notice_number": re.compile(
        r"(?:Notice\s*No\.?|DIN|Reference\s*No\.?)\s*[:#-]\s*([A-Z0-9][A-Z0-9/_-]{2,60})", re.I
    ),
    "notice_type": re.compile(r"\b(ASMT-10|DRC-01A|DRC-01|REG-17|GSTR-3A|SCN)\b", re.I),
    "section": re.compile(
        r"(?:Section|u/s|Sec\.?)\s*[:#-]?\s*([0-9]{2,3}(?:\([0-9a-z]+\))?)", re.I
    ),
    "tax_period": re.compile(
        r"(?:Tax\s*Period|Period|Return\s*Period)\s*[:#-]\s*(\d{4}-\d{2}|[A-Za-z]{3,9}\s+\d{4})",
        re.I,
    ),
    "issue_date": re.compile(
        r"(?:Issue\s*Date|Date\s*of\s*Issue|Dated)\s*[:#-]\s*(\d{4}-\d{2}-\d{2}|\d{2}[/-]\d{2}[/-]\d{4})",
        re.I,
    ),
    "due_date": re.compile(
        r"(?:Response\s*Due\s*Date|Reply\s*By|Due\s*Date)\s*[:#-]\s*(\d{4}-\d{2}-\d{2}|\d{2}[/-]\d{2}[/-]\d{4})",
        re.I,
    ),
    "tax_demand": re.compile(
        r"(?:Demanded\s*Tax|Tax\s*Demand|Shortfall\s*Tax|Tax\s*Payable)\s*[:#-]?\s*(?:INR|Rs\.?)?\s*([0-9,]+(?:\.[0-9]+)?)",
        re.I,
    ),
    "interest": re.compile(
        r"(?:Interest)\s*[:#-]?\s*(?:INR|Rs\.?)?\s*([0-9,]+(?:\.[0-9]+)?)", re.I
    ),
    "penalty": re.compile(r"(?:Penalty)\s*[:#-]?\s*(?:INR|Rs\.?)?\s*([0-9,]+(?:\.[0-9]+)?)", re.I),
}

MONTH_NAME_TO_NUM = {
    "jan": "01",
    "january": "01",
    "feb": "02",
    "february": "02",
    "mar": "03",
    "march": "03",
    "apr": "04",
    "april": "04",
    "may": "05",
    "jun": "06",
    "june": "06",
    "jul": "07",
    "july": "07",
    "aug": "08",
    "august": "08",
    "sep": "09",
    "sept": "09",
    "september": "09",
    "oct": "10",
    "october": "10",
    "nov": "11",
    "november": "11",
    "dec": "12",
    "december": "12",
}


def default_gst_rule_catalog() -> list[dict[str, Any]]:
    """Versioned configurable GST rules covering tolerances, ITC, EWB, and notice SLAs."""
    return [
        {
            "rule_code": "GST-TOL-MATCH",
            "rule_category": "tolerance",
            "title": "Invoice & Return Reconciliation Tolerance Policy",
            "description": (
                "Configurable rounding tolerances and cross-period timing difference window."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "parameters": {
                "taxable_tolerance": "1.00",
                "tax_tolerance": "1.00",
                "cross_period_timing_months": 2,
            },
        },
        {
            "rule_code": "GST-ITC-ELIGIBILITY",
            "rule_category": "itc_eligibility",
            "title": "Sec 16(2), Sec 16(4), Sec 17(5) & Rule 37 ITC Policy",
            "description": (
                "Enforces GSTR-2B reflection, supplier filing, blocked credits u/s 17(5), "
                "Nov 30 sec 16(4) cutoff, and 180-day payment Rule 37 reversal."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "parameters": {
                "require_gstr2b_presence": True,
                "require_supplier_filed": True,
                "require_valid_gstin": True,
                "blocked_keywords_17_5": [
                    "motor vehicle",
                    "car repair",
                    "passenger vehicle",
                    "food",
                    "catering",
                    "club membership",
                    "health insurance",
                    "personal",
                    "gift",
                    "works contract immovable",
                ],
                "blocked_hsn_prefixes": ["8703", "9963"],
                "sec_16_4_cutoff_month": 11,
                "sec_16_4_cutoff_day": 30,
                "rule_37_max_unpaid_days": 180,
                "allow_itc_on_tax_mismatch": False,
            },
        },
        {
            "rule_code": "GST-EWB-CONSISTENCY",
            "rule_category": "ewb_threshold",
            "title": "Rule 138 E-Way Bill Threshold & Consignment Matching Policy",
            "description": (
                "Requires valid active E-Way Bill for goods supplies exceeding 50,000 total value."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "parameters": {
                "consignment_threshold": "50000.00",
                "taxable_tolerance": "10.00",
                "exempt_sac_prefixes": ["99"],
                "exempt_keywords": ["consultancy", "audit", "advisory", "saas", "service only"],
            },
        },
        {
            "rule_code": "GST-NOTICE-SLA",
            "rule_category": "notice_sla",
            "title": "Statutory GST Notice Default Response SLA",
            "description": "Default response days by notice category when due date is implicit.",
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "parameters": {
                "ASMT-10": 30,
                "DRC-01A": 15,
                "DRC-01": 30,
                "SCN": 30,
                "REG-17": 7,
                "GSTR-3A": 15,
                "default_days": 30,
            },
        },
    ]


def ensure_default_gst_rules(
    db: Session,
    *,
    organization_id: uuid.UUID,
    created_by_user_id: uuid.UUID | None = None,
) -> list[GstRule]:
    """Ensure organization has versioned GST rule defaults."""
    existing = list(
        db.scalars(select(GstRule).where(GstRule.organization_id == organization_id)).all()
    )
    if existing:
        return existing

    created: list[GstRule] = []
    for item in default_gst_rule_catalog():
        rule = GstRule(
            organization_id=organization_id,
            version=1,
            created_by_user_id=created_by_user_id,
            **item,
        )
        db.add(rule)
        created.append(rule)
    db.flush()
    return created


def resolve_effective_rule(
    rules: list[GstRule], *, category: str, as_of_date: date
) -> GstRule | None:
    """Select active rule for `category` valid on `as_of_date`, preferring highest version."""
    candidates = [
        r
        for r in rules
        if r.is_active
        and r.rule_category == category
        and r.effective_from <= as_of_date
        and (r.effective_to is None or as_of_date <= r.effective_to)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda r: (r.version, r.effective_from.toordinal()))


def normalize_invoice_number(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", raw.strip().upper())


def is_valid_gstin(gstin: str | None) -> bool:
    if not gstin:
        return False
    return bool(GSTIN_REGEX.fullmatch(gstin.strip().upper()))


def classify_tax_head(*, igst: Decimal, cgst: Decimal, sgst: Decimal) -> str:
    """Classify tax composition deterministically as inter, intra, mixed, or exempt."""
    has_igst = igst > Decimal("0")
    has_cs = (cgst + sgst) > Decimal("0")
    if has_igst and has_cs:
        return "mixed_invalid"
    if has_igst:
        return "inter"
    if has_cs:
        return "intra"
    return "exempt"


def tax_amount_signed(rec: GstReturnRecord) -> Decimal:
    """Return signed tax impact (credit notes negative, invoices/debit notes positive)."""
    base = round_money(rec.igst_amount + rec.cgst_amount + rec.sgst_amount + rec.cess_amount)
    return -base if rec.doc_kind.value == "credit_note" else base


def taxable_signed(rec: GstReturnRecord) -> Decimal:
    """Return signed taxable value (credit notes negative, invoices/debit notes positive)."""
    val = round_money(rec.taxable_value)
    return -val if rec.doc_kind.value == "credit_note" else val


def period_distance_months(period_a: str, period_b: str) -> int:
    """Return absolute month difference between two YYYY-MM periods."""
    try:
        ya, ma = map(int, period_a.split("-"))
        yb, mb = map(int, period_b.split("-"))
        return abs((ya * 12 + ma) - (yb * 12 + mb))
    except Exception:
        return 99


def _parse_flexible_date(raw: str | None) -> date | None:
    if not raw:
        return None
    val = raw.strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            from datetime import datetime

            return datetime.strptime(val, fmt).date()
        except ValueError:
            continue
    return None


def _normalize_period_token(raw: str | None, fallback_date: date) -> str:
    if raw:
        cleaned = raw.strip()
        if re.fullmatch(r"\d{4}-\d{2}", cleaned):
            return cleaned
        m = re.fullmatch(r"([A-Za-z]{3,9})\s+(\d{4})", cleaned)
        if m:
            mon = MONTH_NAME_TO_NUM.get(m.group(1).lower())
            if mon:
                return f"{m.group(2)}-{mon}"
    return fallback_date.strftime("%Y-%m")


def extract_notice_details(
    *,
    file_bytes: bytes,
    filename: str,
    sla_rule: GstRule | None,
    today: date,
) -> dict[str, Any]:
    """Deterministically extract structured metadata from PDF or UTF-8 text/JSON GST notices."""
    raw_text = ""
    if file_bytes.lstrip().startswith(b"%PDF"):
        doc = fitz.open(stream=file_bytes, filetype="pdf")
        raw_text = "\n".join(doc[idx].get_text("text") for idx in range(doc.page_count))
        doc.close()
    else:
        raw_text = file_bytes.decode("utf-8", errors="ignore")

    notice_no_m = NOTICE_PATTERNS["notice_number"].search(raw_text)
    type_m = NOTICE_PATTERNS["notice_type"].search(raw_text)
    sec_m = NOTICE_PATTERNS["section"].search(raw_text)
    gstin_m = GSTIN_SEARCH_REGEX.search(raw_text)
    period_m = NOTICE_PATTERNS["tax_period"].search(raw_text)
    issue_m = NOTICE_PATTERNS["issue_date"].search(raw_text)
    due_m = NOTICE_PATTERNS["due_date"].search(raw_text)
    tax_m = NOTICE_PATTERNS["tax_demand"].search(raw_text)
    int_m = NOTICE_PATTERNS["interest"].search(raw_text)
    pen_m = NOTICE_PATTERNS["penalty"].search(raw_text)

    notice_type = type_m.group(1).upper() if type_m else "ASMT-10"
    issue_dt = _parse_flexible_date(issue_m.group(1) if issue_m else None) or today

    sla_params = (sla_rule.parameters if sla_rule else {}) or {}
    default_sla = int(sla_params.get(notice_type, sla_params.get("default_days", 30)))
    due_dt = _parse_flexible_date(due_m.group(1) if due_m else None) or (
        issue_dt + timedelta(days=default_sla)
    )

    def _amt(m: re.Match[str] | None) -> Decimal:
        if not m:
            return Decimal("0.0000")
        return round_money(m.group(1).replace(",", ""))

    return {
        "notice_number": (
            notice_no_m.group(1).strip() if notice_no_m else filename.rsplit(".", 1)[0]
        ),
        "notice_type": notice_type,
        "section_invoked": f"Section {sec_m.group(1)}" if sec_m else None,
        "gstin": gstin_m.group(1).upper() if gstin_m else None,
        "tax_period": _normalize_period_token(period_m.group(1) if period_m else None, issue_dt),
        "issue_date": issue_dt,
        "response_due_date": due_dt,
        "demanded_tax_amount": _amt(tax_m),
        "demanded_interest_amount": _amt(int_m),
        "demanded_penalty_amount": _amt(pen_m),
        "raw_text_preview": raw_text[:1000],
    }


@dataclass
class ItcEvaluationOutcome:
    itc_status: GstItcStatus
    eligible_itc: Decimal
    ineligible_itc: Decimal
    reversal_itc: Decimal
    discrepancy_type: GstDiscrepancyType
    explanation: str
    supporting_calculation: dict[str, Any]


def evaluate_itc_eligibility_for_purchase(
    *,
    book_rec: GstReturnRecord,
    portal_rec: GstReturnRecord | None,
    match_discrepancy: GstDiscrepancyType,
    is_duplicate_in_books: bool,
    itc_rule: GstRule | None,
    claim_date: date,
) -> ItcEvaluationOutcome:
    """Evaluate ITC eligibility u/s 16 & 17(5); never assume amount match alone establishes ITC."""
    params = (itc_rule.parameters if itc_rule else {}) or {}
    rule_ver = itc_rule.version if itc_rule else 1
    rule_code = itc_rule.rule_code if itc_rule else "GST-ITC-ELIGIBILITY"

    book_tax = round_money(
        book_rec.igst_amount + book_rec.cgst_amount + book_rec.sgst_amount + book_rec.cess_amount
    )

    # Credit notes reverse ITC
    if book_rec.doc_kind.value == "credit_note":
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.REVERSAL_REQUIRED,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=Decimal("0.0000"),
            reversal_itc=book_tax,
            discrepancy_type=GstDiscrepancyType.ITC_REVERSAL_REQUIRED,
            explanation=f"Purchase Credit Note {book_rec.invoice_number} requires ITC reversal.",
            supporting_calculation={
                "rule": f"{rule_code} v{rule_ver}",
                "credit_note_reversal": str(book_tax),
            },
        )

    if is_duplicate_in_books:
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.INELIGIBLE_BLOCKED,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=book_tax,
            reversal_itc=Decimal("0.0000"),
            discrepancy_type=GstDiscrepancyType.DUPLICATE_INVOICE,
            explanation="Duplicate purchase invoice in books is strictly ineligible for ITC.",
            supporting_calculation={"rule": f"{rule_code} v{rule_ver}", "reason": "duplicate"},
        )

    # 1. Section 17(5) Blocked credits check (even if matched in GSTR-2B!)
    blocked_kws = [str(k).lower() for k in params.get("blocked_keywords_17_5") or []]
    blocked_hsns = [str(h) for h in params.get("blocked_hsn_prefixes") or []]
    cat_low = f"{book_rec.expense_category or ''} {book_rec.party_name}".lower()
    hsn_str = (book_rec.hsn_code or "").strip()
    hit_kw = next((k for k in blocked_kws if k in cat_low), None)
    hit_hsn = next((h for h in blocked_hsns if hsn_str.startswith(h)), None)
    if hit_kw or hit_hsn:
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.INELIGIBLE_BLOCKED,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=book_tax,
            reversal_itc=Decimal("0.0000"),
            discrepancy_type=GstDiscrepancyType.ITC_BLOCKED,
            explanation=(
                f"Blocked credit u/s 17(5) ({hit_kw or hit_hsn}) despite invoice amount matching."
            ),
            supporting_calculation={
                "rule": f"{rule_code} v{rule_ver}",
                "section": "17(5)",
                "blocked_trigger": hit_kw or hit_hsn,
                "blocked_itc": str(book_tax),
            },
        )

    # 2. GSTR-2B reflection & supplier filing check u/s 16(2)(aa)
    require_2b = bool(params.get("require_gstr2b_presence", True))
    if require_2b and portal_rec is None:
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.DEFERRED_NOT_IN_2B,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=book_tax,
            reversal_itc=Decimal("0.0000"),
            discrepancy_type=GstDiscrepancyType.MISSING_INVOICE,
            explanation="Deferred u/s 16(2)(aa): invoice not reflected in GSTR-2B.",
            supporting_calculation={"rule": f"{rule_code} v{rule_ver}", "section": "16(2)(aa)"},
        )

    if portal_rec is not None:
        if (portal_rec.itc_available_flag or "Y").upper().startswith("N"):
            return ItcEvaluationOutcome(
                itc_status=GstItcStatus.INELIGIBLE_BLOCKED,
                eligible_itc=Decimal("0.0000"),
                ineligible_itc=book_tax,
                reversal_itc=Decimal("0.0000"),
                discrepancy_type=GstDiscrepancyType.ITC_BLOCKED,
                explanation="GSTR-2B flags ITC Availability = N (ineligible in portal statement).",
                supporting_calculation={"rule": f"{rule_code} v{rule_ver}", "portal_flag": "N"},
            )
        if bool(params.get("require_supplier_filed", True)) and not portal_rec.supplier_filed:
            return ItcEvaluationOutcome(
                itc_status=GstItcStatus.DEFERRED_NOT_IN_2B,
                eligible_itc=Decimal("0.0000"),
                ineligible_itc=book_tax,
                reversal_itc=Decimal("0.0000"),
                discrepancy_type=GstDiscrepancyType.UNMATCHED_RECORD,
                explanation="Supplier GSTR-1/3B filing incomplete; ITC deferred u/s 16(2)(c).",
                supporting_calculation={"rule": f"{rule_code} v{rule_ver}", "section": "16(2)(c)"},
            )

    # 3. GSTIN & Tax classification validity
    if bool(params.get("require_valid_gstin", True)) and (
        not is_valid_gstin(book_rec.party_gstin)
        or match_discrepancy == GstDiscrepancyType.GSTIN_MISMATCH
    ):
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.INELIGIBLE_BLOCKED,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=book_tax,
            reversal_itc=Decimal("0.0000"),
            discrepancy_type=GstDiscrepancyType.GSTIN_MISMATCH,
            explanation="Invalid or mismatched supplier GSTIN disqualifies ITC u/s 16(2).",
            supporting_calculation={
                "rule": f"{rule_code} v{rule_ver}",
                "gstin": book_rec.party_gstin,
            },
        )

    if match_discrepancy == GstDiscrepancyType.TAX_CLASSIFICATION_MISMATCH:
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.INELIGIBLE_BLOCKED,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=book_tax,
            reversal_itc=Decimal("0.0000"),
            discrepancy_type=GstDiscrepancyType.TAX_CLASSIFICATION_MISMATCH,
            explanation=(
                "Tax head classification mismatch (IGST vs CGST+SGST); ITC held until rectified."
            ),
            supporting_calculation={
                "rule": f"{rule_code} v{rule_ver}",
                "reason": "tax_head_mismatch",
            },
        )

    # 4. Section 16(4) Time-bar cutoff (Nov 30 of following FY)
    inv_fy_start = (
        book_rec.invoice_date.year
        if book_rec.invoice_date.month >= 4
        else book_rec.invoice_date.year - 1
    )
    cutoff_dt = date(
        inv_fy_start + 1,
        int(params.get("sec_16_4_cutoff_month", 11)),
        int(params.get("sec_16_4_cutoff_day", 30)),
    )
    if claim_date > cutoff_dt:
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.REVERSAL_REQUIRED,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=Decimal("0.0000"),
            reversal_itc=book_tax,
            discrepancy_type=GstDiscrepancyType.ITC_REVERSAL_REQUIRED,
            explanation=(
                f"Time-barred u/s 16(4) (cutoff {cutoff_dt.isoformat()}); reversal required."
            ),
            supporting_calculation={
                "rule": f"{rule_code} v{rule_ver}",
                "section": "16(4)",
                "cutoff_date": cutoff_dt.isoformat(),
            },
        )

    # 5. Rule 37 180-day unpaid vendor reversal check
    max_days = int(params.get("rule_37_max_unpaid_days", 180))
    if book_rec.payment_days_elapsed > max_days:
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.REVERSAL_REQUIRED,
            eligible_itc=Decimal("0.0000"),
            ineligible_itc=Decimal("0.0000"),
            reversal_itc=book_tax,
            discrepancy_type=GstDiscrepancyType.ITC_REVERSAL_REQUIRED,
            explanation=(
                f"Supplier unpaid for {book_rec.payment_days_elapsed} days (>{max_days}d Rule 37); "
                "ITC reversal required."
            ),
            supporting_calculation={
                "rule": f"{rule_code} v{rule_ver}",
                "rule_37_days": book_rec.payment_days_elapsed,
            },
        )

    # 6. Portal tax amount cap & variance check
    portal_tax = (
        round_money(
            portal_rec.igst_amount
            + portal_rec.cgst_amount
            + portal_rec.sgst_amount
            + portal_rec.cess_amount
        )
        if portal_rec
        else Decimal("0.0000")
    )
    if portal_rec is not None and book_tax > portal_tax + Decimal("1.00"):
        excess = round_money(book_tax - portal_tax)
        return ItcEvaluationOutcome(
            itc_status=GstItcStatus.PARTIAL_ELIGIBLE,
            eligible_itc=portal_tax,
            ineligible_itc=excess,
            reversal_itc=excess,
            discrepancy_type=GstDiscrepancyType.TAX_AMOUNT_DIFF,
            explanation=(
                f"Books tax ({book_tax:.2f}) exceeds GSTR-2B ({portal_tax:.2f}); "
                f"eligible capped at {portal_tax:.2f}, excess {excess:.2f} marked for reversal."
            ),
            supporting_calculation={
                "rule": f"{rule_code} v{rule_ver}",
                "eligible_itc": str(portal_tax),
                "excess_reversal": str(excess),
            },
        )

    return ItcEvaluationOutcome(
        itc_status=GstItcStatus.ELIGIBLE,
        eligible_itc=book_tax,
        ineligible_itc=Decimal("0.0000"),
        reversal_itc=Decimal("0.0000"),
        discrepancy_type=GstDiscrepancyType.MATCHED,
        explanation="Eligible u/s 16(2): matched GSTR-2B, valid GSTIN, non-17(5), within cutoffs.",
        supporting_calculation={"rule": f"{rule_code} v{rule_ver}", "eligible_itc": str(book_tax)},
    )
