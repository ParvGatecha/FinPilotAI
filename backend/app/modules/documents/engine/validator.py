"""Deterministic arithmetic engine, GST/PAN validation, and duplicate detection."""

from __future__ import annotations

import re
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.financial import round_money
from app.modules.documents.models import DocumentRecord, DocumentType
from app.modules.documents.schemas import (
    DeterministicTotals,
    ExtractedDocumentData,
    FieldEvidence,
    ValidationIssue,
)

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]{1}$")
TOLERANCE = Decimal("0.05")


def compute_deterministic_totals(
    data: ExtractedDocumentData,
) -> tuple[DeterministicTotals, list[ValidationIssue]]:
    """Recompute all line and document totals using Decimal; never trust LLM arithmetic."""
    issues: list[ValidationIssue] = []

    line_taxable_sum = Decimal("0.00")
    for idx, item in enumerate(data.line_items):
        if item.quantity is not None and item.unit_price is not None:
            expected_taxable = round_money(item.quantity * item.unit_price)
            if item.taxable_amount is not None:
                diff = abs(round_money(item.taxable_amount) - expected_taxable)
                if diff > TOLERANCE:
                    issues.append(
                        ValidationIssue(
                            code="LINE_ARITHMETIC_MISMATCH",
                            severity="error",
                            field=f"line_items[{idx}].taxable_amount",
                            message=(
                                f"Line {idx + 1} ({item.description}) taxable amount "
                                f"{item.taxable_amount} != qty*price {expected_taxable}."
                            ),
                        )
                    )
            line_taxable_sum += expected_taxable
        elif item.taxable_amount is not None:
            line_taxable_sum += round_money(item.taxable_amount)

    if not data.line_items and data.taxable_amount is not None:
        line_taxable_sum = round_money(data.taxable_amount)
    elif (
        data.line_items
        and data.taxable_amount is not None
        and abs(round_money(data.taxable_amount) - round_money(line_taxable_sum)) > TOLERANCE
    ):
        issues.append(
            ValidationIssue(
                code="SUBTOTAL_MISMATCH",
                severity="error",
                field="taxable_amount",
                message=(
                    f"Extracted taxable subtotal {round_money(data.taxable_amount)} "
                    f"!= deterministic line sum {round_money(line_taxable_sum)}."
                ),
            )
        )

    cgst = round_money(data.cgst_amount) if data.cgst_amount is not None else Decimal("0.00")
    sgst = round_money(data.sgst_amount) if data.sgst_amount is not None else Decimal("0.00")
    igst = round_money(data.igst_amount) if data.igst_amount is not None else Decimal("0.00")

    total_tax = round_money(cgst + sgst + igst)
    computed_total = round_money(line_taxable_sum + total_tax)
    extracted_total = round_money(data.total_amount) if data.total_amount is not None else None

    discrepancy = Decimal("0.00")
    has_discrepancy = False
    if extracted_total is not None and line_taxable_sum > Decimal("0.00"):
        discrepancy = round_money(abs(extracted_total - computed_total))
        if discrepancy > TOLERANCE:
            has_discrepancy = True
            issues.append(
                ValidationIssue(
                    code="INVALID_TOTAL_MISMATCH",
                    severity="error",
                    field="total_amount",
                    message=(
                        f"Extracted total ({extracted_total}) does not equal deterministic "
                        f"sum ({computed_total} = {round_money(line_taxable_sum)} + {total_tax})."
                    ),
                )
            )

    return (
        DeterministicTotals(
            line_taxable_sum=round_money(line_taxable_sum),
            cgst_amount=cgst,
            sgst_amount=sgst,
            igst_amount=igst,
            total_tax_amount=total_tax,
            computed_total=computed_total,
            extracted_total=extracted_total,
            arithmetic_discrepancy=discrepancy,
            has_discrepancy=has_discrepancy,
        ),
        issues,
    )


def validate_business_rules(
    db: Session,
    *,
    organization_id: uuid.UUID,
    document_id: uuid.UUID,
    document_type: DocumentType,
    file_sha256: str,
    data: ExtractedDocumentData,
    image_quality_score: float | None,
) -> tuple[DeterministicTotals, list[ValidationIssue], uuid.UUID | None]:
    """Run deterministic arithmetic, GST/PAN, required field, and duplicate checks."""
    totals, issues = compute_deterministic_totals(data)

    # 1. Missing required fields
    if document_type == DocumentType.UNKNOWN:
        issues.append(
            ValidationIssue(
                code="UNCLASSIFIED_DOCUMENT",
                severity="error",
                field="document_type",
                message="Document could not be classified into a supported accounting type.",
            )
        )
    if not data.document_number:
        issues.append(
            ValidationIssue(
                code="MISSING_REQUIRED_FIELD",
                severity="error",
                field="document_number",
                message="Document number is missing and requires human review.",
            )
        )
    if not data.document_date:
        issues.append(
            ValidationIssue(
                code="MISSING_REQUIRED_FIELD",
                severity="error",
                field="document_date",
                message="Document date is missing and requires human review.",
            )
        )
    if data.total_amount is None:
        issues.append(
            ValidationIssue(
                code="MISSING_REQUIRED_FIELD",
                severity="error",
                field="total_amount",
                message="Total amount is missing and requires human review.",
            )
        )

    # 2. Due date >= document date
    if data.document_date and data.due_date and data.due_date < data.document_date:
        issues.append(
            ValidationIssue(
                code="INVALID_DUE_DATE",
                severity="error",
                field="due_date",
                message="Due date cannot precede the document date.",
            )
        )

    # 3. GSTIN & PAN validation
    for label, gstin_val in (
        ("gstin", data.gstin),
        ("supplier.gstin", data.supplier.gstin),
        ("customer.gstin", data.customer.gstin),
    ):
        if gstin_val:
            cleaned = gstin_val.strip().upper()
            state_code = cleaned[:2]
            if not GSTIN_REGEX.match(cleaned) or not (
                state_code.isdigit() and 1 <= int(state_code) <= 38
            ):
                issues.append(
                    ValidationIssue(
                        code="INVALID_GSTIN",
                        severity="error",
                        field=label,
                        message=f"GSTIN '{gstin_val}' failed Indian 15-character GSTIN validation.",
                    )
                )

    if data.pan:
        cleaned_pan = data.pan.strip().upper()
        if not PAN_REGEX.match(cleaned_pan):
            issues.append(
                ValidationIssue(
                    code="INVALID_PAN",
                    severity="error",
                    field="pan",
                    message=f"PAN '{data.pan}' failed 10-character PAN validation.",
                )
            )
        elif data.gstin and GSTIN_REGEX.match(data.gstin.strip().upper()):
            embedded_pan = data.gstin.strip().upper()[2:12]
            if embedded_pan != cleaned_pan:
                issues.append(
                    ValidationIssue(
                        code="PAN_GSTIN_MISMATCH",
                        severity="warning",
                        field="pan",
                        message=(f"PAN '{cleaned_pan}' does not match GSTIN PAN '{embedded_pan}'."),
                    )
                )

    # 4. Tax split consistency
    if totals.igst_amount > Decimal("0.00") and (
        totals.cgst_amount > Decimal("0.00") or totals.sgst_amount > Decimal("0.00")
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_TAX_SPLIT",
                severity="error",
                field="igst_amount",
                message="Document cannot combine IGST with CGST/SGST.",
            )
        )
    elif (totals.cgst_amount > Decimal("0.00") or totals.sgst_amount > Decimal("0.00")) and (
        totals.cgst_amount != totals.sgst_amount
    ):
        issues.append(
            ValidationIssue(
                code="UNEQUAL_CGST_SGST",
                severity="error",
                field="cgst_amount",
                message=f"CGST ({totals.cgst_amount}) must equal SGST ({totals.sgst_amount}).",
            )
        )

    # 5. Image quality warning
    if image_quality_score is not None and image_quality_score < 0.45:
        issues.append(
            ValidationIssue(
                code="LOW_IMAGE_QUALITY",
                severity="warning",
                field=None,
                message=f"Low scan/image quality ({image_quality_score}); verify extracted values.",
            )
        )

    # 6. Duplicate document detection (file hash OR semantic identity within organization)
    duplicate_of: uuid.UUID | None = db.scalar(
        select(DocumentRecord.id).where(
            DocumentRecord.organization_id == organization_id,
            DocumentRecord.id != document_id,
            DocumentRecord.file_sha256 == file_sha256,
        )
    )
    if duplicate_of is None and data.document_number:
        candidates = db.scalars(
            select(DocumentRecord).where(
                DocumentRecord.organization_id == organization_id,
                DocumentRecord.id != document_id,
                DocumentRecord.document_type == document_type,
            )
        ).all()
        target_num = data.document_number.strip().upper()
        target_party = (data.gstin or data.supplier.name or "").strip().upper()
        for cand in candidates:
            cand_data = cand.extracted_data or {}
            cand_num = str(cand_data.get("document_number") or "").strip().upper()
            cand_party = (
                str(cand_data.get("gstin") or (cand_data.get("supplier") or {}).get("name") or "")
                .strip()
                .upper()
            )
            if cand_num == target_num and (
                not target_party or not cand_party or cand_party == target_party
            ):
                duplicate_of = cand.id
                break

    if duplicate_of is not None:
        issues.append(
            ValidationIssue(
                code="DUPLICATE_DOCUMENT",
                severity="error",
                field="document_number",
                message=f"Duplicate document detected (matches document {duplicate_of}).",
            )
        )

    return totals, issues, duplicate_of


def compute_overall_confidence(
    *,
    classification_confidence: float,
    evidence: dict[str, FieldEvidence],
    issues: list[ValidationIssue],
    image_quality_score: float | None,
) -> float:
    """Compute overall document extraction confidence in [0.0, 1.0]."""
    critical_keys = ("document_number", "document_date", "total_amount", "supplier.name")
    scores = [evidence[k].confidence for k in critical_keys if k in evidence]
    base = sum(scores) / len(scores) if scores else 0.0
    combined = 0.25 * classification_confidence + 0.75 * base
    if image_quality_score is not None and image_quality_score < 0.45:
        combined *= 0.85
    error_count = sum(1 for item in issues if item.severity == "error")
    combined = max(0.0, combined - 0.1 * error_count)
    return round(min(1.0, combined), 3)
