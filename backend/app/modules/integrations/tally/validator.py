"""Deterministic voucher validation layer executed prior to Tally posting."""

import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, ForbiddenError
from app.core.financial import round_ledger, round_money
from app.modules.approvals.models import ApprovalRequest, ApprovalStatus
from app.modules.integrations.models import TallyMasterRecord, TallyVoucher
from app.modules.integrations.tally.schemas import TallyVoucherDraftCreate

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
MIN_VOUCHER_DATE = date(1900, 1, 1)


def validate_voucher_payload(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    payload: TallyVoucherDraftCreate,
    exclude_voucher_id: uuid.UUID | None = None,
) -> None:
    """Validate ledger existence, balance, dates, amounts, GST fields, and duplicate refs."""
    errors: list[str] = []

    # 1. Voucher date validation
    max_allowed_date = date.today() + timedelta(days=30)
    if payload.voucher_date < MIN_VOUCHER_DATE or payload.voucher_date > max_allowed_date:
        errors.append(
            f"Voucher date {payload.voucher_date.isoformat()} is outside allowed range "
            f"({MIN_VOUCHER_DATE.isoformat()} to {max_allowed_date.isoformat()})."
        )

    # 2. Amounts and debit/credit balance validation
    debit_sum = Decimal("0.0000")
    credit_sum = Decimal("0.0000")
    debit_count = 0
    credit_count = 0

    required_ledgers: set[str] = set()
    if payload.party_ledger_name:
        required_ledgers.add(payload.party_ledger_name.strip())

    for idx, entry in enumerate(payload.entries):
        ledger = entry.ledger_name.strip()
        required_ledgers.add(ledger)
        if entry.amount <= Decimal("0"):
            errors.append(f"Entry #{idx + 1} ({ledger}) amount must be greater than zero.")
        rounded_amt = round_ledger(entry.amount)
        if entry.is_debit:
            debit_sum += rounded_amt
            debit_count += 1
        else:
            credit_sum += rounded_amt
            credit_count += 1

    if debit_count == 0 or credit_count == 0:
        errors.append("Voucher must contain at least one debit entry and one credit entry.")

    if round_ledger(debit_sum) != round_ledger(credit_sum):
        errors.append(
            f"Unbalanced voucher: debits ({debit_sum:.2f}) != credits ({credit_sum:.2f})."
        )

    if payload.total_amount <= Decimal("0"):
        errors.append("Total amount must be greater than zero.")
    elif round_money(payload.total_amount) != round_money(debit_sum):
        errors.append(
            f"Total amount ({round_money(payload.total_amount)}) does not match "
            f"voucher debit sum ({round_money(debit_sum)})."
        )

    # 3. GST validation where applicable
    if payload.gst_applicable:
        if not payload.place_of_supply or not payload.place_of_supply.strip():
            errors.append("Place of supply is required when GST is applicable.")
        if payload.party_gstin:
            gstin = payload.party_gstin.strip().upper()
            if not GSTIN_REGEX.match(gstin):
                errors.append(f"Invalid GSTIN format: '{payload.party_gstin}'.")

        cgst = round_money(payload.cgst_amount)
        sgst = round_money(payload.sgst_amount)
        igst = round_money(payload.igst_amount)

        if cgst < Decimal("0") or sgst < Decimal("0") or igst < Decimal("0"):
            errors.append("GST tax amounts cannot be negative.")
        if igst > Decimal("0") and (cgst > Decimal("0") or sgst > Decimal("0")):
            errors.append("GST cannot combine IGST with CGST/SGST on the same voucher.")
        if (cgst > Decimal("0") or sgst > Decimal("0")) and cgst != sgst:
            errors.append("Intra-state GST requires CGST and SGST amounts to be equal.")
        if cgst + sgst + igst <= Decimal("0"):
            errors.append("GST-applicable voucher must declare positive CGST/SGST or IGST.")

    # 4. Ledger existence check against synced Tally masters
    existing_ledgers = set(
        db.scalars(
            select(TallyMasterRecord.name).where(
                TallyMasterRecord.organization_id == organization_id,
                TallyMasterRecord.connection_id == connection_id,
                TallyMasterRecord.master_type == "ledger",
                TallyMasterRecord.name.in_(required_ledgers),
            )
        ).all()
    )
    missing_ledgers = sorted(required_ledgers - existing_ledgers)
    if missing_ledgers:
        errors.append(
            f"Unknown Tally ledger(s) not found in synced masters: {', '.join(missing_ledgers)}."
        )

    if errors:
        raise AppError(
            message="Voucher validation failed.",
            code="VOUCHER_VALIDATION_FAILED",
            status_code=422,
            details={"errors": errors},
        )

    # 5. Duplicate external reference check
    dup_query = select(TallyVoucher.id).where(
        TallyVoucher.organization_id == organization_id,
        TallyVoucher.connection_id == connection_id,
        TallyVoucher.direction == "outbound",
        TallyVoucher.external_reference == payload.external_reference.strip(),
    )
    if exclude_voucher_id is not None:
        dup_query = dup_query.where(TallyVoucher.id != exclude_voucher_id)
    if db.scalar(dup_query) is not None:
        raise ConflictError(
            f"Duplicate external reference '{payload.external_reference}' already exists "
            "for this Tally connection."
        )


def validate_approval_for_posting(
    db: Session,
    *,
    organization_id: uuid.UUID,
    voucher: TallyVoucher,
    approval_request_id: uuid.UUID,
) -> ApprovalRequest:
    """Enforce mandatory human approval before any voucher can be queued to Tally."""
    approval = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_request_id,
            ApprovalRequest.organization_id == organization_id,
        )
    )
    if approval is None:
        raise ForbiddenError("Approval record not found for this organization.")

    if approval.resource_type != "tally_voucher" or approval.resource_id != voucher.id:
        raise ForbiddenError("Approval record does not belong to this voucher.")

    if approval.status != ApprovalStatus.APPROVED:
        raise ForbiddenError(
            f"Voucher cannot be posted because approval status is '{approval.status.value}'."
        )

    return approval
