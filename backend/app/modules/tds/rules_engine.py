"""Deterministic, versioned TDS rule configuration, evaluation, and due-date calculator."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.financial import round_money
from app.modules.tds.models import TdsRule

PAN_CAPTURE_REGEX = re.compile(r"\b([A-Z]{5}[0-9]{4}[A-Z])\b", re.I)
SECTION_TAG_REGEX = re.compile(r"\b(192|194[A-Z]?)\b", re.I)
TDS_LEDGER_REGEX = re.compile(r"(\btds\b|tax\s*deducted\s*at\s*source|\b194[a-z]?\b)", re.I)
GST_LEDGER_REGEX = re.compile(r"\b(cgst|sgst|igst|utgst|input\s*gst|output\s*gst)\b", re.I)

INDIVIDUAL_PAN_TYPES = {"P", "H"}
CORPORATE_PAN_TYPES = {"C", "F", "A", "B", "L", "J", "G", "T"}
INDIVIDUAL_NAME_HINTS = ("individual", "huf", "proprietor", "freelanc", "consultant")
CORPORATE_NAME_HINTS = ("pvt", "private", "ltd", "limited", "llp", "corp", "company", "inc")


def default_statutory_rule_catalog() -> list[dict[str, Any]]:
    """Default configurable rule catalog carrying explicit section, dates, thresholds & rules."""
    return [
        {
            "rule_code": "194C-IND",
            "section_code": "194C",
            "title": "Contractor Payments (Individual / HUF)",
            "description": (
                "Sec 194C: 1% on contractor/sub-contractor works for Individual/HUF payees "
                "exceeding single 30,000 or annual 100,000 threshold."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "rate_percent": Decimal("1.0000"),
            "higher_rate_no_pan_percent": Decimal("20.0000"),
            "single_transaction_threshold": Decimal("30000.0000"),
            "annual_cumulative_threshold": Decimal("100000.0000"),
            "due_day_of_next_month": 7,
            "march_due_day": 30,
            "conditions": {
                "payee_types": ["individual", "huf"],
                "ledger_keywords": [
                    "contractor",
                    "subcontractor",
                    "labour",
                    "civil",
                    "fabrication",
                    "freight",
                    "transport",
                    "catering",
                ],
                "narration_keywords": ["contract", "194c", "labour", "work contract", "transport"],
                "exclude_gst_from_base": True,
                "require_pan_check": False,
            },
        },
        {
            "rule_code": "194C-CORP",
            "section_code": "194C",
            "title": "Contractor Payments (Company / Firm)",
            "description": (
                "Sec 194C: 2% on contractor/sub-contractor works for Corporate/Firm payees "
                "exceeding single 30,000 or annual 100,000 threshold."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "rate_percent": Decimal("2.0000"),
            "higher_rate_no_pan_percent": Decimal("20.0000"),
            "single_transaction_threshold": Decimal("30000.0000"),
            "annual_cumulative_threshold": Decimal("100000.0000"),
            "due_day_of_next_month": 7,
            "march_due_day": 30,
            "conditions": {
                "payee_types": ["company", "firm"],
                "ledger_keywords": [
                    "contractor",
                    "subcontractor",
                    "labour",
                    "civil",
                    "fabrication",
                    "freight",
                    "transport",
                    "catering",
                ],
                "narration_keywords": ["contract", "194c", "labour", "work contract", "transport"],
                "exclude_gst_from_base": True,
                "require_pan_check": False,
            },
        },
        {
            "rule_code": "194J-TECH",
            "section_code": "194J",
            "title": "Fees for Technical Services / Call Centre",
            "description": (
                "Sec 194J(a): 2% on technical service fees above 30,000 annual threshold."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "rate_percent": Decimal("2.0000"),
            "higher_rate_no_pan_percent": Decimal("20.0000"),
            "single_transaction_threshold": Decimal("0.0000"),
            "annual_cumulative_threshold": Decimal("30000.0000"),
            "due_day_of_next_month": 7,
            "march_due_day": 30,
            "conditions": {
                "payee_types": ["all"],
                "ledger_keywords": ["technical", "software", "engineering", "it support", "saas"],
                "narration_keywords": ["technical", "194j-tech", "194ja", "engineering fee"],
                "exclude_gst_from_base": True,
                "require_pan_check": False,
            },
        },
        {
            "rule_code": "194J-PROF",
            "section_code": "194J",
            "title": "Professional & Consultancy Fees",
            "description": (
                "Sec 194J(b): 10% on professional/legal/audit fees above 30,000 annual threshold."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "rate_percent": Decimal("10.0000"),
            "higher_rate_no_pan_percent": Decimal("20.0000"),
            "single_transaction_threshold": Decimal("0.0000"),
            "annual_cumulative_threshold": Decimal("30000.0000"),
            "due_day_of_next_month": 7,
            "march_due_day": 30,
            "conditions": {
                "payee_types": ["all"],
                "ledger_keywords": [
                    "professional",
                    "consultancy",
                    "legal",
                    "audit",
                    "advisory",
                    "retainership",
                ],
                "narration_keywords": ["professional", "consultancy", "audit", "legal", "194j"],
                "exclude_gst_from_base": True,
                "require_pan_check": False,
            },
        },
        {
            "rule_code": "194I-RENT",
            "section_code": "194I",
            "title": "Rent of Land, Building, or Furniture",
            "description": (
                "Sec 194I(b): 10% on immovable property rent above 240,000 annual threshold."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": None,
            "rate_percent": Decimal("10.0000"),
            "higher_rate_no_pan_percent": Decimal("20.0000"),
            "single_transaction_threshold": Decimal("0.0000"),
            "annual_cumulative_threshold": Decimal("240000.0000"),
            "due_day_of_next_month": 7,
            "march_due_day": 30,
            "conditions": {
                "payee_types": ["all"],
                "ledger_keywords": [
                    "rent",
                    "lease",
                    "office rent",
                    "warehouse rent",
                    "godown rent",
                ],
                "narration_keywords": ["rent", "lease", "194i"],
                "exclude_gst_from_base": True,
                "require_pan_check": False,
            },
        },
        {
            "rule_code": "194H-COMM",
            "section_code": "194H",
            "title": "Commission or Brokerage",
            "description": (
                "Sec 194H: 5% on commission or brokerage payments above 15,000 annual threshold."
            ),
            "effective_from": date(2024, 4, 1),
            "effective_to": date(2024, 9, 30),
            "rate_percent": Decimal("5.0000"),
            "higher_rate_no_pan_percent": Decimal("20.0000"),
            "single_transaction_threshold": Decimal("0.0000"),
            "annual_cumulative_threshold": Decimal("15000.0000"),
            "due_day_of_next_month": 7,
            "march_due_day": 30,
            "conditions": {
                "payee_types": ["all"],
                "ledger_keywords": ["commission", "brokerage", "agency fee"],
                "narration_keywords": ["commission", "brokerage", "194h"],
                "exclude_gst_from_base": True,
                "require_pan_check": False,
            },
        },
        {
            "rule_code": "194H-COMM-V2",
            "section_code": "194H",
            "title": "Commission or Brokerage (Revised Rate)",
            "description": (
                "Sec 194H (Finance Act 2024 effective Oct 1, 2024): 2% on commission/brokerage "
                "above 15,000 annual threshold."
            ),
            "effective_from": date(2024, 10, 1),
            "effective_to": None,
            "rate_percent": Decimal("2.0000"),
            "higher_rate_no_pan_percent": Decimal("20.0000"),
            "single_transaction_threshold": Decimal("0.0000"),
            "annual_cumulative_threshold": Decimal("15000.0000"),
            "due_day_of_next_month": 7,
            "march_due_day": 30,
            "conditions": {
                "payee_types": ["all"],
                "ledger_keywords": ["commission", "brokerage", "agency fee"],
                "narration_keywords": ["commission", "brokerage", "194h"],
                "exclude_gst_from_base": True,
                "require_pan_check": False,
            },
        },
    ]


def ensure_default_rules(
    db: Session,
    *,
    organization_id: uuid.UUID,
    created_by_user_id: uuid.UUID | None = None,
) -> list[TdsRule]:
    """Ensure organization has an initial configurable set of effective-dated TDS rules."""
    existing = list(
        db.scalars(select(TdsRule).where(TdsRule.organization_id == organization_id)).all()
    )
    if existing:
        return existing

    created: list[TdsRule] = []
    for item in default_statutory_rule_catalog():
        rule = TdsRule(
            organization_id=organization_id,
            version=1,
            created_by_user_id=created_by_user_id,
            **item,
        )
        db.add(rule)
        created.append(rule)
    db.flush()
    return created


def compute_financial_year(inv_date: date) -> str:
    """Return Indian FY label such as '2026-27' (April 1 to March 31)."""
    start_year = inv_date.year if inv_date.month >= 4 else inv_date.year - 1
    end_suffix = str(start_year + 1)[-2:]
    return f"{start_year}-{end_suffix}"


def compute_tds_payment_due_date(
    inv_date: date,
    *,
    due_day_of_next_month: int = 7,
    march_due_day: int = 30,
) -> date:
    """Compute statutory TDS remittance due date for a deduction month.

    Standard months: `due_day_of_next_month` (default 7th) of the following month.
    March deductions: `march_due_day` (default 30th) of April in the same calendar year.
    """
    if inv_date.month == 3:
        return date(inv_date.year, 4, march_due_day)
    if inv_date.month == 12:
        return date(inv_date.year + 1, 1, due_day_of_next_month)
    return date(inv_date.year, inv_date.month + 1, due_day_of_next_month)


def extract_pan_and_payee_type(
    *,
    party_name: str,
    party_gstin: str | None,
    narration: str | None,
    master_raw_data: dict[str, Any] | None = None,
) -> tuple[str | None, str]:
    """Deterministically resolve vendor PAN and deductee category."""
    raw = master_raw_data or {}
    pan: str | None = str(raw.get("pan") or "").strip().upper() or None
    if not pan and party_gstin and len(party_gstin.strip()) == 15:
        candidate = party_gstin.strip()[2:12].upper()
        if PAN_CAPTURE_REGEX.fullmatch(candidate):
            pan = candidate
    if not pan and narration:
        m = PAN_CAPTURE_REGEX.search(narration.upper())
        if m:
            pan = m.group(1).upper()

    explicit_payee = str(raw.get("payee_type") or raw.get("deductee_type") or "").strip().lower()
    if explicit_payee in ("individual", "huf", "company", "firm"):
        return pan, explicit_payee

    if narration:
        low_narr = narration.lower()
        if "payee:individual" in low_narr or "payee: individual" in low_narr or "huf" in low_narr:
            return pan, "individual"
        if "payee:company" in low_narr or "payee: company" in low_narr or "payee:firm" in low_narr:
            return pan, "company"

    if pan and len(pan) == 10:
        fourth = pan[3]
        if fourth in INDIVIDUAL_PAN_TYPES:
            return pan, "individual"
        if fourth in CORPORATE_PAN_TYPES:
            return pan, "company"

    low_party = party_name.lower()
    if any(tok in low_party for tok in CORPORATE_NAME_HINTS):
        return pan, "company"
    if any(tok in low_party for tok in INDIVIDUAL_NAME_HINTS):
        return pan, "individual"
    return pan, "company"


def inspect_voucher_amounts(
    *,
    entries: list[dict[str, Any]],
    total_amount: Decimal,
    cgst_amount: Decimal,
    sgst_amount: Decimal,
    igst_amount: Decimal,
    party_ledger_name: str | None,
) -> tuple[Decimal, Decimal, Decimal, str | None, str | None]:
    """Extract gross amount, GST excluded, Tally-deducted TDS, expense ledger, & TDS ledger."""
    debit_sum = Decimal("0.0000")
    gst_from_entries = Decimal("0.0000")
    tally_tds = Decimal("0.0000")
    tds_ledgers: list[str] = []
    expense_ledgers: list[str] = []

    party_lower = (party_ledger_name or "").strip().lower()

    for entry in entries:
        ledger = str(entry.get("ledger_name") or "").strip()
        amt = round_money(entry.get("amount") or "0")
        is_debit = bool(entry.get("is_debit"))
        low_ledger = ledger.lower()

        if TDS_LEDGER_REGEX.search(ledger) and not is_debit:
            tally_tds = round_money(tally_tds + amt)
            tds_ledgers.append(ledger)
            continue

        if GST_LEDGER_REGEX.search(low_ledger):
            gst_from_entries = round_money(gst_from_entries + amt)

        if is_debit:
            debit_sum = round_money(debit_sum + amt)
            if not GST_LEDGER_REGEX.search(low_ledger) and low_ledger != party_lower:
                expense_ledgers.append(ledger)

    gross = round_money(max(debit_sum, total_amount))
    explicit_gst = round_money(cgst_amount + sgst_amount + igst_amount)
    gst_excluded = explicit_gst if explicit_gst > 0 else gst_from_entries
    gst_excluded = min(gst_excluded, gross)

    return (
        gross,
        gst_excluded,
        tally_tds,
        expense_ledgers[0] if expense_ledgers else None,
        ", ".join(tds_ledgers) if tds_ledgers else None,
    )


@dataclass
class TdsEvaluationOutcome:
    rule: TdsRule | None
    taxable_base: Decimal
    applicable_rate: Decimal
    computed_tds: Decimal
    threshold_reason: str
    due_date: date


def match_rule_for_voucher(
    *,
    rules: list[TdsRule],
    inv_date: date,
    payee_type: str,
    expense_ledger_name: str | None,
    tds_ledger_name: str | None,
    narration: str | None,
    master_raw_data: dict[str, Any] | None = None,
) -> TdsRule | None:
    """Deterministically select best matching active rule version valid on inv_date."""
    applicable = [
        r
        for r in rules
        if r.is_active
        and r.effective_from <= inv_date
        and (r.effective_to is None or inv_date <= r.effective_to)
    ]

    hint_sources = " ".join(
        p for p in (tds_ledger_name, expense_ledger_name, narration) if p
    ).strip()
    master_sec = str((master_raw_data or {}).get("tds_section") or "").strip().upper()
    tag_match = SECTION_TAG_REGEX.search(hint_sources)
    hinted_section = master_sec or (tag_match.group(1).upper() if tag_match else "")

    exp_lower = (expense_ledger_name or "").lower()
    narr_lower = (narration or "").lower()
    tds_lower = (tds_ledger_name or "").lower()
    combined_lower = f"{exp_lower} {narr_lower} {tds_lower}".strip()

    best_rule: TdsRule | None = None
    best_score = 0

    for rule in applicable:
        cond = rule.conditions or {}
        payee_types = [str(p).lower() for p in cond.get("payee_types") or ["all"]]
        if "all" not in payee_types and payee_type.lower() not in payee_types:
            continue

        score = 0
        if hinted_section and rule.section_code.upper() == hinted_section:
            score += 100

        for kw in cond.get("ledger_keywords") or []:
            kw_low = str(kw).lower().strip()
            if kw_low and (kw_low in exp_lower or kw_low in tds_lower):
                score += 20

        for kw in cond.get("narration_keywords") or []:
            kw_low = str(kw).lower().strip()
            if kw_low and kw_low in combined_lower:
                score += 10

        # Require either section tag or keyword match so ordinary exempt purchases don't false-match
        if score <= 0:
            continue

        # Tie-breaker: prefer higher version then latest effective_from
        candidate_rank = (score, rule.version, rule.effective_from.toordinal())
        if best_rule is None or candidate_rank > (
            best_score,
            best_rule.version,
            best_rule.effective_from.toordinal(),
        ):
            best_rule = rule
            best_score = score

    return best_rule


def evaluate_tds_liability(
    *,
    rule: TdsRule | None,
    inv_date: date,
    gross_amount: Decimal,
    gst_excluded_amount: Decimal,
    party_pan: str | None,
    prior_fy_section_cumulative_base: Decimal,
) -> TdsEvaluationOutcome:
    """Calculate deterministic TDS liability strictly from rule parameters and thresholds."""
    if rule is None:
        due_dt = compute_tds_payment_due_date(inv_date)
        return TdsEvaluationOutcome(
            rule=None,
            taxable_base=round_money(max(Decimal("0"), gross_amount - gst_excluded_amount)),
            applicable_rate=Decimal("0.0000"),
            computed_tds=Decimal("0.0000"),
            threshold_reason="no_matching_rule",
            due_date=due_dt,
        )

    cond = rule.conditions or {}
    exclude_gst = bool(cond.get("exclude_gst_from_base", True))
    taxable_base = round_money(
        max(Decimal("0"), gross_amount - (gst_excluded_amount if exclude_gst else Decimal("0")))
    )
    due_dt = compute_tds_payment_due_date(
        inv_date,
        due_day_of_next_month=rule.due_day_of_next_month,
        march_due_day=rule.march_due_day,
    )

    single_thr = round_money(rule.single_transaction_threshold)
    annual_thr = round_money(rule.annual_cumulative_threshold)
    cumulative_with_current = round_money(prior_fy_section_cumulative_base + taxable_base)

    threshold_met = False
    reason = "below_threshold"
    if single_thr > 0 and taxable_base >= single_thr:
        threshold_met = True
        reason = f"single_threshold_met (>={single_thr:.2f})"
    elif annual_thr > 0 and cumulative_with_current > annual_thr:
        threshold_met = True
        reason = f"annual_cumulative_exceeded (>{annual_thr:.2f})"
    elif single_thr == 0 and annual_thr == 0:
        threshold_met = True
        reason = "no_threshold_exemption"

    if not threshold_met or taxable_base <= 0:
        return TdsEvaluationOutcome(
            rule=rule,
            taxable_base=taxable_base,
            applicable_rate=Decimal("0.0000"),
            computed_tds=Decimal("0.0000"),
            threshold_reason=reason,
            due_date=due_dt,
        )

    rate = rule.rate_percent
    if (
        bool(cond.get("require_pan_check", False))
        and not party_pan
        and rule.higher_rate_no_pan_percent
    ):
        rate = rule.higher_rate_no_pan_percent
        reason = f"{reason}; no_pan_higher_rate"

    computed_tds = round_money(taxable_base * rate / Decimal("100"))
    return TdsEvaluationOutcome(
        rule=rule,
        taxable_base=taxable_base,
        applicable_rate=rate,
        computed_tds=computed_tds,
        threshold_reason=reason,
        due_date=due_dt,
    )
