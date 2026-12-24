"""Core 6-category GST reconciliation engine producing itemized findings and accuracy stats."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from app.core.financial import round_money
from app.modules.gst.models import (
    GstCheckCategory,
    GstDiscrepancyType,
    GstItcStatus,
    GstNoticeRecord,
    GstReturnRecord,
    GstRule,
)
from app.modules.gst.rules_engine import (
    classify_tax_head,
    evaluate_itc_eligibility_for_purchase,
    is_valid_gstin,
    period_distance_months,
    tax_amount_signed,
    taxable_signed,
)


@dataclass
class ProposedReconItem:
    check_category: GstCheckCategory
    discrepancy_type: GstDiscrepancyType
    discrepancy_flags: list[str]
    primary_record_id: uuid.UUID | None
    counterparty_record_id: uuid.UUID | None
    invoice_number: str
    invoice_date: date | None
    return_period: str
    counterparty_return_period: str | None
    is_timing_difference: bool
    is_credit_note: bool
    party_name: str | None
    book_gstin: str | None
    portal_gstin: str | None
    book_taxable_value: Decimal
    portal_taxable_value: Decimal
    taxable_variance: Decimal
    book_tax_amount: Decimal
    portal_tax_amount: Decimal
    tax_variance: Decimal
    book_tax_classification: str | None
    portal_tax_classification: str | None
    itc_status: GstItcStatus = GstItcStatus.NOT_APPLICABLE
    eligible_itc_amount: Decimal = Decimal("0.0000")
    ineligible_itc_amount: Decimal = Decimal("0.0000")
    itc_reversal_amount: Decimal = Decimal("0.0000")
    supporting_calculation: dict[str, Any] = field(default_factory=dict)
    explanation: str = ""


def _compare_pair(
    *,
    category: GstCheckCategory,
    book: GstReturnRecord,
    portal: GstReturnRecord,
    taxable_tol: Decimal,
    tax_tol: Decimal,
    timing_window: int,
    rule_label: str,
) -> ProposedReconItem:
    flags: list[str] = []
    b_gstin = (book.party_gstin or "").strip().upper() or None
    p_gstin = (portal.party_gstin or "").strip().upper() or None

    if b_gstin != p_gstin or (b_gstin and not is_valid_gstin(b_gstin)):
        flags.append(GstDiscrepancyType.GSTIN_MISMATCH.value)

    b_class = classify_tax_head(igst=book.igst_amount, cgst=book.cgst_amount, sgst=book.sgst_amount)
    p_class = classify_tax_head(
        igst=portal.igst_amount, cgst=portal.cgst_amount, sgst=portal.sgst_amount
    )
    if b_class != p_class or b_class == "mixed_invalid" or p_class == "mixed_invalid":
        flags.append(GstDiscrepancyType.TAX_CLASSIFICATION_MISMATCH.value)

    b_taxable = taxable_signed(book)
    p_taxable = taxable_signed(portal)
    taxable_var = round_money(b_taxable - p_taxable)
    if abs(taxable_var) > taxable_tol:
        flags.append(GstDiscrepancyType.TAXABLE_VALUE_DIFF.value)

    b_tax = tax_amount_signed(book)
    p_tax = tax_amount_signed(portal)
    tax_var = round_money(b_tax - p_tax)
    if abs(tax_var) > tax_tol:
        flags.append(GstDiscrepancyType.TAX_AMOUNT_DIFF.value)

    is_timing = False
    if book.return_period != portal.return_period:
        dist = period_distance_months(book.return_period, portal.return_period)
        is_timing = dist <= timing_window
        flags.append(GstDiscrepancyType.TIMING_DIFFERENCE.value)

    primary_disc = GstDiscrepancyType.MATCHED if not flags else GstDiscrepancyType(flags[0])
    explanation = (
        "Exact match within GST rule tolerances."
        if primary_disc == GstDiscrepancyType.MATCHED
        else (
            f"Identified {', '.join(flags)} between books ({book.return_period}) "
            f"and portal ({portal.return_period})."
        )
    )
    return ProposedReconItem(
        check_category=category,
        discrepancy_type=primary_disc,
        discrepancy_flags=flags,
        primary_record_id=book.id,
        counterparty_record_id=portal.id,
        invoice_number=book.invoice_number,
        invoice_date=book.invoice_date,
        return_period=book.return_period,
        counterparty_return_period=portal.return_period,
        is_timing_difference=is_timing,
        is_credit_note=(
            book.doc_kind.value == "credit_note" or portal.doc_kind.value == "credit_note"
        ),
        party_name=book.party_name or portal.party_name,
        book_gstin=b_gstin,
        portal_gstin=p_gstin,
        book_taxable_value=b_taxable,
        portal_taxable_value=p_taxable,
        taxable_variance=taxable_var,
        book_tax_amount=b_tax,
        portal_tax_amount=p_tax,
        tax_variance=tax_var,
        book_tax_classification=b_class,
        portal_tax_classification=p_class,
        supporting_calculation={
            "rule": rule_label,
            "taxable_tolerance": str(taxable_tol),
            "tax_tolerance": str(tax_tol),
            "doc_kind": book.doc_kind.value,
        },
        explanation=explanation,
    )


def reconcile_invoice_pair_category(
    *,
    category: GstCheckCategory,
    book_records: list[GstReturnRecord],
    portal_records: list[GstReturnRecord],
    return_period: str,
    tol_rule: GstRule | None,
) -> tuple[
    list[ProposedReconItem],
    dict[uuid.UUID, tuple[GstReturnRecord | None, GstDiscrepancyType, bool]],
]:
    """Run Check 1 (Purchase vs 2B) or Check 2 (Sales vs 1) with dedup, CN/DN, and timing diffs."""
    params = (tol_rule.parameters if tol_rule else {}) or {}
    taxable_tol = round_money(params.get("taxable_tolerance", "1.00"))
    tax_tol = round_money(params.get("tax_tolerance", "1.00"))
    timing_window = int(params.get("cross_period_timing_months", 2))
    rule_label = f"{tol_rule.rule_code} v{tol_rule.version}" if tol_rule else "GST-TOL-MATCH v1"

    items: list[ProposedReconItem] = []
    match_lookup: dict[uuid.UUID, tuple[GstReturnRecord | None, GstDiscrepancyType, bool]] = {}

    def _dedup(records: list[GstReturnRecord], *, side_label: str) -> list[GstReturnRecord]:
        seen: dict[tuple[str, str], GstReturnRecord] = {}
        unique: list[GstReturnRecord] = []
        for rec in records:
            key = (rec.normalized_invoice_number, rec.doc_kind.value)
            if key in seen:
                b_taxable = taxable_signed(rec) if side_label == "books" else Decimal("0.0000")
                p_taxable = taxable_signed(rec) if side_label == "portal" else Decimal("0.0000")
                b_tax = tax_amount_signed(rec) if side_label == "books" else Decimal("0.0000")
                p_tax = tax_amount_signed(rec) if side_label == "portal" else Decimal("0.0000")
                items.append(
                    ProposedReconItem(
                        check_category=category,
                        discrepancy_type=GstDiscrepancyType.DUPLICATE_INVOICE,
                        discrepancy_flags=[GstDiscrepancyType.DUPLICATE_INVOICE.value],
                        primary_record_id=rec.id if side_label == "books" else None,
                        counterparty_record_id=rec.id if side_label == "portal" else None,
                        invoice_number=rec.invoice_number,
                        invoice_date=rec.invoice_date,
                        return_period=rec.return_period,
                        counterparty_return_period=None,
                        is_timing_difference=False,
                        is_credit_note=(rec.doc_kind.value == "credit_note"),
                        party_name=rec.party_name,
                        book_gstin=rec.party_gstin if side_label == "books" else None,
                        portal_gstin=rec.party_gstin if side_label == "portal" else None,
                        book_taxable_value=b_taxable,
                        portal_taxable_value=p_taxable,
                        taxable_variance=round_money(b_taxable - p_taxable),
                        book_tax_amount=b_tax,
                        portal_tax_amount=p_tax,
                        tax_variance=round_money(b_tax - p_tax),
                        book_tax_classification=classify_tax_head(
                            igst=rec.igst_amount, cgst=rec.cgst_amount, sgst=rec.sgst_amount
                        )
                        if side_label == "books"
                        else None,
                        portal_tax_classification=classify_tax_head(
                            igst=rec.igst_amount, cgst=rec.cgst_amount, sgst=rec.sgst_amount
                        )
                        if side_label == "portal"
                        else None,
                        supporting_calculation={"rule": rule_label, "duplicate_side": side_label},
                        explanation=(
                            f"Duplicate {rec.doc_kind.value} {rec.invoice_number} in {side_label}."
                        ),
                    )
                )
                if side_label == "books":
                    match_lookup[rec.id] = (None, GstDiscrepancyType.DUPLICATE_INVOICE, True)
            else:
                seen[key] = rec
                unique.append(rec)
        return unique

    clean_books = _dedup(book_records, side_label="books")
    clean_portal = _dedup(portal_records, side_label="portal")

    portal_by_key: dict[tuple[str, str], GstReturnRecord] = {
        (p.normalized_invoice_number, p.doc_kind.value): p for p in clean_portal
    }
    matched_portal_ids: set[uuid.UUID] = set()

    for b in clean_books:
        key = (b.normalized_invoice_number, b.doc_kind.value)
        p = portal_by_key.get(key)
        # Fallback match if same invoice number had opposite doc_kind (classification mismatch)
        if p is None:
            p = next(
                (
                    cand
                    for cand in clean_portal
                    if cand.id not in matched_portal_ids
                    and cand.normalized_invoice_number == b.normalized_invoice_number
                ),
                None,
            )

        if p is not None:
            matched_portal_ids.add(p.id)
            if b.return_period != return_period and p.return_period != return_period:
                match_lookup[b.id] = (p, GstDiscrepancyType.MATCHED, False)
                continue
            proposed = _compare_pair(
                category=category,
                book=b,
                portal=p,
                taxable_tol=taxable_tol,
                tax_tol=tax_tol,
                timing_window=timing_window,
                rule_label=rule_label,
            )
            if b.doc_kind != p.doc_kind and (
                GstDiscrepancyType.TAX_CLASSIFICATION_MISMATCH.value
                not in proposed.discrepancy_flags
            ):
                proposed.discrepancy_flags.append(
                    GstDiscrepancyType.TAX_CLASSIFICATION_MISMATCH.value
                )
                proposed.discrepancy_type = GstDiscrepancyType(proposed.discrepancy_flags[0])
            items.append(proposed)
            match_lookup[b.id] = (p, proposed.discrepancy_type, False)
        elif b.return_period == return_period:
            # Book invoice in current target period missing in portal
            b_taxable = taxable_signed(b)
            b_tax = tax_amount_signed(b)
            items.append(
                ProposedReconItem(
                    check_category=category,
                    discrepancy_type=GstDiscrepancyType.MISSING_INVOICE,
                    discrepancy_flags=[GstDiscrepancyType.MISSING_INVOICE.value],
                    primary_record_id=b.id,
                    counterparty_record_id=None,
                    invoice_number=b.invoice_number,
                    invoice_date=b.invoice_date,
                    return_period=b.return_period,
                    counterparty_return_period=None,
                    is_timing_difference=False,
                    is_credit_note=(b.doc_kind.value == "credit_note"),
                    party_name=b.party_name,
                    book_gstin=b.party_gstin,
                    portal_gstin=None,
                    book_taxable_value=b_taxable,
                    portal_taxable_value=Decimal("0.0000"),
                    taxable_variance=b_taxable,
                    book_tax_amount=b_tax,
                    portal_tax_amount=Decimal("0.0000"),
                    tax_variance=b_tax,
                    book_tax_classification=classify_tax_head(
                        igst=b.igst_amount, cgst=b.cgst_amount, sgst=b.sgst_amount
                    ),
                    portal_tax_classification=None,
                    supporting_calculation={"rule": rule_label, "missing_in": "portal"},
                    explanation=(
                        f"Invoice {b.invoice_number} in Tally books missing from GST return."
                    ),
                )
            )
            match_lookup[b.id] = (None, GstDiscrepancyType.MISSING_INVOICE, False)

    for p in clean_portal:
        if p.id not in matched_portal_ids and p.return_period == return_period:
            p_taxable = taxable_signed(p)
            p_tax = tax_amount_signed(p)
            items.append(
                ProposedReconItem(
                    check_category=category,
                    discrepancy_type=GstDiscrepancyType.UNMATCHED_RECORD,
                    discrepancy_flags=[
                        GstDiscrepancyType.UNMATCHED_RECORD.value,
                        GstDiscrepancyType.MISSING_INVOICE.value,
                    ],
                    primary_record_id=None,
                    counterparty_record_id=p.id,
                    invoice_number=p.invoice_number,
                    invoice_date=p.invoice_date,
                    return_period=p.return_period,
                    counterparty_return_period=None,
                    is_timing_difference=False,
                    is_credit_note=(p.doc_kind.value == "credit_note"),
                    party_name=p.party_name,
                    book_gstin=None,
                    portal_gstin=p.party_gstin,
                    book_taxable_value=Decimal("0.0000"),
                    portal_taxable_value=p_taxable,
                    taxable_variance=round_money(-p_taxable),
                    book_tax_amount=Decimal("0.0000"),
                    portal_tax_amount=p_tax,
                    tax_variance=round_money(-p_tax),
                    book_tax_classification=None,
                    portal_tax_classification=classify_tax_head(
                        igst=p.igst_amount, cgst=p.cgst_amount, sgst=p.sgst_amount
                    ),
                    supporting_calculation={"rule": rule_label, "missing_in": "tally_books"},
                    explanation=f"Portal record {p.invoice_number} not recorded in Tally books.",
                )
            )

    return items, match_lookup


def reconcile_gstr1_vs_gstr3b(
    *,
    gstr1_records: list[GstReturnRecord],
    gstr3b_records: list[GstReturnRecord],
    return_period: str,
    tol_rule: GstRule | None,
) -> list[ProposedReconItem]:
    """Check 3: Reconcile aggregated GSTR-1 outward liability vs GSTR-3B Table 3.1."""
    params = (tol_rule.parameters if tol_rule else {}) or {}
    taxable_tol = round_money(params.get("taxable_tolerance", "1.00"))
    tax_tol = round_money(params.get("tax_tolerance", "1.00"))
    rule_label = f"{tol_rule.rule_code} v{tol_rule.version}" if tol_rule else "GST-TOL-MATCH v1"

    period_g1 = [r for r in gstr1_records if r.return_period == return_period]
    period_g3 = [r for r in gstr3b_records if r.return_period == return_period]
    items: list[ProposedReconItem] = []

    if len(period_g3) > 1:
        for dup in period_g3[1:]:
            items.append(
                ProposedReconItem(
                    check_category=GstCheckCategory.GSTR1_VS_3B,
                    discrepancy_type=GstDiscrepancyType.DUPLICATE_INVOICE,
                    discrepancy_flags=[GstDiscrepancyType.DUPLICATE_INVOICE.value],
                    primary_record_id=None,
                    counterparty_record_id=dup.id,
                    invoice_number=dup.invoice_number,
                    invoice_date=dup.invoice_date,
                    return_period=return_period,
                    counterparty_return_period=return_period,
                    is_timing_difference=False,
                    is_credit_note=False,
                    party_name="GSTR-3B Duplicate Return",
                    book_gstin=None,
                    portal_gstin=dup.own_gstin,
                    book_taxable_value=Decimal("0.0000"),
                    portal_taxable_value=round_money(dup.taxable_value),
                    taxable_variance=round_money(-dup.taxable_value),
                    book_tax_amount=Decimal("0.0000"),
                    portal_tax_amount=tax_amount_signed(dup),
                    tax_variance=round_money(-tax_amount_signed(dup)),
                    book_tax_classification=None,
                    portal_tax_classification=classify_tax_head(
                        igst=dup.igst_amount, cgst=dup.cgst_amount, sgst=dup.sgst_amount
                    ),
                    supporting_calculation={"rule": rule_label},
                    explanation=f"Duplicate GSTR-3B return summary uploaded for {return_period}.",
                )
            )

    # Deduplicate GSTR-1 records before summing
    seen_g1: dict[tuple[str, str], GstReturnRecord] = {}
    for r in period_g1:
        k = (r.normalized_invoice_number, r.doc_kind.value)
        if k not in seen_g1:
            seen_g1[k] = r
    uniq_g1 = list(seen_g1.values())

    g1_taxable = round_money(sum((taxable_signed(r) for r in uniq_g1), Decimal("0")))
    g1_igst = round_money(
        sum(
            (
                -r.igst_amount if r.doc_kind.value == "credit_note" else r.igst_amount
                for r in uniq_g1
            ),
            Decimal("0"),
        )
    )
    g1_cgst = round_money(
        sum(
            (
                -r.cgst_amount if r.doc_kind.value == "credit_note" else r.cgst_amount
                for r in uniq_g1
            ),
            Decimal("0"),
        )
    )
    g1_sgst = round_money(
        sum(
            (
                -r.sgst_amount if r.doc_kind.value == "credit_note" else r.sgst_amount
                for r in uniq_g1
            ),
            Decimal("0"),
        )
    )
    g1_tax = round_money(g1_igst + g1_cgst + g1_sgst)
    g1_own_gstin = next((r.own_gstin for r in uniq_g1 if r.own_gstin), None)

    if not uniq_g1 and not period_g3:
        return items

    if not period_g3:
        items.append(
            ProposedReconItem(
                check_category=GstCheckCategory.GSTR1_VS_3B,
                discrepancy_type=GstDiscrepancyType.MISSING_INVOICE,
                discrepancy_flags=[GstDiscrepancyType.MISSING_INVOICE.value],
                primary_record_id=uniq_g1[0].id if uniq_g1 else None,
                counterparty_record_id=None,
                invoice_number=f"GSTR3B-{return_period}",
                invoice_date=None,
                return_period=return_period,
                counterparty_return_period=None,
                is_timing_difference=False,
                is_credit_note=False,
                party_name="GSTR-3B Outward Summary",
                book_gstin=g1_own_gstin,
                portal_gstin=None,
                book_taxable_value=g1_taxable,
                portal_taxable_value=Decimal("0.0000"),
                taxable_variance=g1_taxable,
                book_tax_amount=g1_tax,
                portal_tax_amount=Decimal("0.0000"),
                tax_variance=g1_tax,
                book_tax_classification="summary",
                portal_tax_classification=None,
                supporting_calculation={"rule": rule_label, "gstr1_count": len(uniq_g1)},
                explanation=(
                    f"GSTR-1 has {len(uniq_g1)} records but GSTR-3B missing for {return_period}."
                ),
            )
        )
        return items

    g3 = period_g3[0]
    g3_taxable = round_money(g3.taxable_value)
    g3_igst = round_money(g3.igst_amount)
    g3_cgst = round_money(g3.cgst_amount)
    g3_sgst = round_money(g3.sgst_amount)
    g3_tax = round_money(g3_igst + g3_cgst + g3_sgst)

    flags: list[str] = []
    if g1_own_gstin and g3.own_gstin and g1_own_gstin.upper() != g3.own_gstin.upper():
        flags.append(GstDiscrepancyType.GSTIN_MISMATCH.value)
    if not uniq_g1:
        flags.append(GstDiscrepancyType.UNMATCHED_RECORD.value)
    if abs(g1_taxable - g3_taxable) > taxable_tol:
        flags.append(GstDiscrepancyType.TAXABLE_VALUE_DIFF.value)
    if (
        abs(g1_igst - g3_igst) > tax_tol
        or abs(g1_cgst - g3_cgst) > tax_tol
        or abs(g1_sgst - g3_sgst) > tax_tol
    ):
        # Detect tax head swap (IGST vs CGST+SGST) even when total tax happens to match
        if abs(g1_tax - g3_tax) <= tax_tol and (abs(g1_igst - g3_igst) > tax_tol):
            flags.append(GstDiscrepancyType.TAX_CLASSIFICATION_MISMATCH.value)
        else:
            flags.append(GstDiscrepancyType.TAX_AMOUNT_DIFF.value)

    primary = GstDiscrepancyType.MATCHED if not flags else GstDiscrepancyType(flags[0])
    items.append(
        ProposedReconItem(
            check_category=GstCheckCategory.GSTR1_VS_3B,
            discrepancy_type=primary,
            discrepancy_flags=flags,
            primary_record_id=uniq_g1[0].id if uniq_g1 else None,
            counterparty_record_id=g3.id,
            invoice_number=f"GSTR1-VS-3B-{return_period}",
            invoice_date=g3.invoice_date,
            return_period=return_period,
            counterparty_return_period=return_period,
            is_timing_difference=False,
            is_credit_note=any(r.doc_kind.value == "credit_note" for r in uniq_g1),
            party_name="Monthly Outward Return Summary",
            book_gstin=g1_own_gstin,
            portal_gstin=g3.own_gstin,
            book_taxable_value=g1_taxable,
            portal_taxable_value=g3_taxable,
            taxable_variance=round_money(g1_taxable - g3_taxable),
            book_tax_amount=g1_tax,
            portal_tax_amount=g3_tax,
            tax_variance=round_money(g1_tax - g3_tax),
            book_tax_classification=f"IGST:{g1_igst:.2f}/CGST:{g1_cgst:.2f}/SGST:{g1_sgst:.2f}",
            portal_tax_classification=f"IGST:{g3_igst:.2f}/CGST:{g3_cgst:.2f}/SGST:{g3_sgst:.2f}",
            supporting_calculation={
                "rule": rule_label,
                "g1_igst": str(g1_igst),
                "g3_igst": str(g3_igst),
                "g1_cgst_sgst": str(round_money(g1_cgst + g1_sgst)),
                "g3_cgst_sgst": str(round_money(g3_cgst + g3_sgst)),
            },
            explanation=(
                "GSTR-1 net outward liability reconciles cleanly with GSTR-3B Table 3.1."
                if primary == GstDiscrepancyType.MATCHED
                else f"GSTR-1 vs GSTR-3B variance: {', '.join(flags)}."
            ),
        )
    )
    return items


def reconcile_gstr1_vs_ewb(
    *,
    gstr1_records: list[GstReturnRecord],
    ewb_records: list[GstReturnRecord],
    return_period: str,
    ewb_rule: GstRule | None,
) -> list[ProposedReconItem]:
    """Check 4: Match GSTR-1 goods consignments above Rule 138 threshold against E-Way Bills."""
    params = (ewb_rule.parameters if ewb_rule else {}) or {}
    threshold = round_money(params.get("consignment_threshold", "50000.00"))
    taxable_tol = round_money(params.get("taxable_tolerance", "10.00"))
    exempt_sac = tuple(str(p) for p in params.get("exempt_sac_prefixes") or ["99"])
    rule_label = (
        f"{ewb_rule.rule_code} v{ewb_rule.version}" if ewb_rule else "GST-EWB-CONSISTENCY v1"
    )

    period_g1 = [
        r
        for r in gstr1_records
        if r.return_period == return_period and r.doc_kind.value == "invoice"
    ]
    period_ewb = [r for r in ewb_records if r.return_period == return_period]
    items: list[ProposedReconItem] = []

    ewb_by_inv: dict[str, list[GstReturnRecord]] = {}
    for e in period_ewb:
        ewb_by_inv.setdefault(e.normalized_invoice_number, []).append(e)

    matched_ewb_ids: set[uuid.UUID] = set()

    for inv in period_g1:
        candidates = ewb_by_inv.get(inv.normalized_invoice_number, [])
        active_cands = [c for c in candidates if (c.ewb_status or "active").lower() != "cancelled"]

        if len(active_cands) > 1:
            for extra in active_cands[1:]:
                matched_ewb_ids.add(extra.id)
                items.append(
                    ProposedReconItem(
                        check_category=GstCheckCategory.GSTR1_VS_EWB,
                        discrepancy_type=GstDiscrepancyType.DUPLICATE_INVOICE,
                        discrepancy_flags=[GstDiscrepancyType.DUPLICATE_INVOICE.value],
                        primary_record_id=inv.id,
                        counterparty_record_id=extra.id,
                        invoice_number=inv.invoice_number,
                        invoice_date=extra.invoice_date,
                        return_period=return_period,
                        counterparty_return_period=extra.return_period,
                        is_timing_difference=False,
                        is_credit_note=False,
                        party_name=inv.party_name,
                        book_gstin=inv.party_gstin,
                        portal_gstin=extra.party_gstin,
                        book_taxable_value=Decimal("0.0000"),
                        portal_taxable_value=round_money(extra.taxable_value),
                        taxable_variance=round_money(-extra.taxable_value),
                        book_tax_amount=Decimal("0.0000"),
                        portal_tax_amount=tax_amount_signed(extra),
                        tax_variance=round_money(-tax_amount_signed(extra)),
                        book_tax_classification=None,
                        portal_tax_classification=classify_tax_head(
                            igst=extra.igst_amount, cgst=extra.cgst_amount, sgst=extra.sgst_amount
                        ),
                        supporting_calculation={"rule": rule_label, "ewb_number": extra.ewb_number},
                        explanation=(
                            f"Multiple active E-Way Bills for invoice {inv.invoice_number}."
                        ),
                    )
                )

        if active_cands:
            ewb = active_cands[0]
            matched_ewb_ids.add(ewb.id)
            proposed = _compare_pair(
                category=GstCheckCategory.GSTR1_VS_EWB,
                book=inv,
                portal=ewb,
                taxable_tol=taxable_tol,
                tax_tol=taxable_tol,
                timing_window=1,
                rule_label=rule_label,
            )
            proposed.supporting_calculation["ewb_number"] = ewb.ewb_number
            items.append(proposed)
        else:
            # Check if invoice exceeds EWB threshold and is a goods supply (not SAC 99 service)
            is_sac_exempt = bool(inv.hsn_code and inv.hsn_code.strip().startswith(exempt_sac))
            needs_ewb = inv.is_goods_supply and not is_sac_exempt and inv.invoice_total > threshold
            if needs_ewb:
                inv_tax = tax_amount_signed(inv)
                items.append(
                    ProposedReconItem(
                        check_category=GstCheckCategory.GSTR1_VS_EWB,
                        discrepancy_type=GstDiscrepancyType.MISSING_INVOICE,
                        discrepancy_flags=[GstDiscrepancyType.MISSING_INVOICE.value],
                        primary_record_id=inv.id,
                        counterparty_record_id=None,
                        invoice_number=inv.invoice_number,
                        invoice_date=inv.invoice_date,
                        return_period=return_period,
                        counterparty_return_period=None,
                        is_timing_difference=False,
                        is_credit_note=False,
                        party_name=inv.party_name,
                        book_gstin=inv.party_gstin,
                        portal_gstin=None,
                        book_taxable_value=round_money(inv.taxable_value),
                        portal_taxable_value=Decimal("0.0000"),
                        taxable_variance=round_money(inv.taxable_value),
                        book_tax_amount=inv_tax,
                        portal_tax_amount=Decimal("0.0000"),
                        tax_variance=inv_tax,
                        book_tax_classification=classify_tax_head(
                            igst=inv.igst_amount, cgst=inv.cgst_amount, sgst=inv.sgst_amount
                        ),
                        portal_tax_classification=None,
                        supporting_calculation={
                            "rule": rule_label,
                            "ewb_threshold": str(threshold),
                            "invoice_total": str(inv.invoice_total),
                        },
                        explanation=(
                            f"Goods invoice {inv.invoice_number} (total {inv.invoice_total:.2f} > "
                            f"{threshold:.2f}) has no active E-Way Bill."
                        ),
                    )
                )

    for ewb in period_ewb:
        if ewb.id not in matched_ewb_ids:
            ewb_tax = tax_amount_signed(ewb)
            items.append(
                ProposedReconItem(
                    check_category=GstCheckCategory.GSTR1_VS_EWB,
                    discrepancy_type=GstDiscrepancyType.UNMATCHED_RECORD,
                    discrepancy_flags=[GstDiscrepancyType.UNMATCHED_RECORD.value],
                    primary_record_id=None,
                    counterparty_record_id=ewb.id,
                    invoice_number=ewb.invoice_number,
                    invoice_date=ewb.invoice_date,
                    return_period=return_period,
                    counterparty_return_period=ewb.return_period,
                    is_timing_difference=False,
                    is_credit_note=False,
                    party_name=ewb.party_name,
                    book_gstin=None,
                    portal_gstin=ewb.party_gstin,
                    book_taxable_value=Decimal("0.0000"),
                    portal_taxable_value=round_money(ewb.taxable_value),
                    taxable_variance=round_money(-ewb.taxable_value),
                    book_tax_amount=Decimal("0.0000"),
                    portal_tax_amount=ewb_tax,
                    tax_variance=round_money(-ewb_tax),
                    book_tax_classification=None,
                    portal_tax_classification=classify_tax_head(
                        igst=ewb.igst_amount, cgst=ewb.cgst_amount, sgst=ewb.sgst_amount
                    ),
                    supporting_calculation={"rule": rule_label, "ewb_number": ewb.ewb_number},
                    explanation=(
                        f"E-Way Bill {ewb.ewb_number or ewb.invoice_number} has no matching "
                        "GSTR-1 invoice."
                    ),
                )
            )
    return items


def evaluate_itc_category(
    *,
    purchase_records: list[GstReturnRecord],
    match_lookup: dict[uuid.UUID, tuple[GstReturnRecord | None, GstDiscrepancyType, bool]],
    return_period: str,
    itc_rule: GstRule | None,
    as_of_date: date,
) -> list[ProposedReconItem]:
    """Check 5: Evaluate ITC eligibility & reversals across period purchase invoices & CNs."""
    items: list[ProposedReconItem] = []
    for rec in purchase_records:
        if rec.return_period != return_period:
            continue
        portal_rec, match_disc, is_dup = match_lookup.get(
            rec.id, (None, GstDiscrepancyType.MISSING_INVOICE, False)
        )
        out = evaluate_itc_eligibility_for_purchase(
            book_rec=rec,
            portal_rec=portal_rec,
            match_discrepancy=match_disc,
            is_duplicate_in_books=is_dup,
            itc_rule=itc_rule,
            claim_date=as_of_date,
        )
        book_tax = tax_amount_signed(rec)
        portal_tax = tax_amount_signed(portal_rec) if portal_rec else Decimal("0.0000")
        items.append(
            ProposedReconItem(
                check_category=GstCheckCategory.ITC_ELIGIBILITY,
                discrepancy_type=out.discrepancy_type,
                discrepancy_flags=[out.discrepancy_type.value]
                if out.discrepancy_type != GstDiscrepancyType.MATCHED
                else [],
                primary_record_id=rec.id,
                counterparty_record_id=portal_rec.id if portal_rec else None,
                invoice_number=rec.invoice_number,
                invoice_date=rec.invoice_date,
                return_period=rec.return_period,
                counterparty_return_period=portal_rec.return_period if portal_rec else None,
                is_timing_difference=bool(
                    portal_rec and portal_rec.return_period != rec.return_period
                ),
                is_credit_note=(rec.doc_kind.value == "credit_note"),
                party_name=rec.party_name,
                book_gstin=rec.party_gstin,
                portal_gstin=portal_rec.party_gstin if portal_rec else None,
                book_taxable_value=taxable_signed(rec),
                portal_taxable_value=taxable_signed(portal_rec)
                if portal_rec
                else Decimal("0.0000"),
                taxable_variance=round_money(
                    taxable_signed(rec)
                    - (taxable_signed(portal_rec) if portal_rec else Decimal("0"))
                ),
                book_tax_amount=book_tax,
                portal_tax_amount=portal_tax,
                tax_variance=round_money(book_tax - portal_tax),
                book_tax_classification=classify_tax_head(
                    igst=rec.igst_amount, cgst=rec.cgst_amount, sgst=rec.sgst_amount
                ),
                portal_tax_classification=(
                    classify_tax_head(
                        igst=portal_rec.igst_amount,
                        cgst=portal_rec.cgst_amount,
                        sgst=portal_rec.sgst_amount,
                    )
                    if portal_rec
                    else None
                ),
                itc_status=out.itc_status,
                eligible_itc_amount=out.eligible_itc,
                ineligible_itc_amount=out.ineligible_itc,
                itc_reversal_amount=out.reversal_itc,
                supporting_calculation=out.supporting_calculation,
                explanation=out.explanation,
            )
        )
    return items


def reconcile_notices_category(
    *,
    notices: list[GstNoticeRecord],
    prior_items: list[ProposedReconItem],
    return_period: str,
    own_gstin: str | None,
) -> list[ProposedReconItem]:
    """Check 6: Cross-check uploaded GST notices against reconciled period variances."""
    items: list[ProposedReconItem] = []
    seen_notices: set[str] = set()
    explained_variance_pool = round_money(
        sum(
            (
                abs(i.tax_variance) + i.ineligible_itc_amount + i.itc_reversal_amount
                for i in prior_items
            ),
            Decimal("0"),
        )
    )

    for notice in notices:
        if notice.tax_period and notice.tax_period != return_period:
            continue
        flags: list[str] = []
        norm_no = notice.notice_number.strip().upper()
        if norm_no in seen_notices:
            flags.append(GstDiscrepancyType.DUPLICATE_INVOICE.value)
        seen_notices.add(norm_no)

        if own_gstin and notice.gstin and own_gstin.upper() != notice.gstin.upper():
            flags.append(GstDiscrepancyType.GSTIN_MISMATCH.value)

        demand = round_money(notice.demanded_tax_amount)
        unexplained = round_money(demand - explained_variance_pool)
        if abs(unexplained) > Decimal("1.00"):
            flags.append(GstDiscrepancyType.NOTICE_VARIANCE.value)

        primary_disc = GstDiscrepancyType.MATCHED if not flags else GstDiscrepancyType(flags[0])
        items.append(
            ProposedReconItem(
                check_category=GstCheckCategory.NOTICE_MANAGEMENT,
                discrepancy_type=primary_disc,
                discrepancy_flags=flags,
                primary_record_id=None,
                counterparty_record_id=None,
                invoice_number=notice.notice_number,
                invoice_date=notice.issue_date,
                return_period=return_period,
                counterparty_return_period=notice.tax_period,
                is_timing_difference=False,
                is_credit_note=False,
                party_name=f"{notice.notice_type} ({notice.section_invoked or 'General'})",
                book_gstin=own_gstin,
                portal_gstin=notice.gstin,
                book_taxable_value=Decimal("0.0000"),
                portal_taxable_value=Decimal("0.0000"),
                taxable_variance=Decimal("0.0000"),
                book_tax_amount=explained_variance_pool,
                portal_tax_amount=demand,
                tax_variance=unexplained,
                book_tax_classification="recon_pool",
                portal_tax_classification=notice.notice_type,
                supporting_calculation={
                    "notice_id": str(notice.id),
                    "response_due_date": notice.response_due_date.isoformat(),
                    "explained_variance_pool": str(explained_variance_pool),
                    "demanded_tax": str(demand),
                    "unexplained_delta": str(unexplained),
                },
                explanation=(
                    f"Notice {notice.notice_number} ({notice.notice_type}) demand {demand:.2f} "
                    f"reconciled against period variance pool {explained_variance_pool:.2f}."
                ),
            )
        )
    return items
