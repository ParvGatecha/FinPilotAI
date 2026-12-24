"""Pydantic schemas for bank statement import, matching, manual linking, and settlements."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.reconciliation.models import (
    BankStatementDirection,
    ReconciliationMatchStatus,
    ReconciliationMatchType,
    ReconciliationRunStatus,
)


class BankStatementTransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    statement_id: uuid.UUID
    row_number: int
    txn_date: date
    description: str
    reference_number: str | None
    utr_number: str | None
    invoice_reference: str | None
    extracted_party_name: str | None
    direction: BankStatementDirection
    amount: Decimal
    running_balance: Decimal | None
    is_duplicate: bool
    duplicate_of_txn_id: uuid.UUID | None
    reconciliation_status: str
    matched_amount: Decimal


class BankStatementImportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    tally_connection_id: uuid.UUID | None
    bank_ledger_name: str | None
    filename: str
    file_format: str
    total_transactions: int
    matched_transactions: int
    unmatched_transactions: int
    duplicate_transactions: int
    status: ReconciliationRunStatus
    summary_metrics: dict[str, Any]
    created_at: datetime
    transactions: list[BankStatementTransactionResponse] = Field(default_factory=list)


class AccountingEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    tally_connection_id: uuid.UUID | None
    tally_voucher_id: uuid.UUID | None
    source_kind: str
    expected_direction: BankStatementDirection
    entry_date: date
    voucher_number: str | None
    reference_number: str | None
    party_name: str | None
    narration: str | None
    amount: Decimal
    matched_amount: Decimal
    reconciliation_status: str


class ReconciliationMatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    statement_id: uuid.UUID | None
    match_type: ReconciliationMatchType
    match_mode: str
    status: ReconciliationMatchStatus
    confidence_score: float
    explanation: dict[str, Any]
    bank_total_amount: Decimal
    accounting_total_amount: Decimal
    amount_difference: Decimal
    date_difference_days: int
    is_partial_payment: bool
    bank_ledger_name: str | None
    tally_voucher_id: uuid.UUID | None
    workflow_instance_id: uuid.UUID | None
    posting_result: dict[str, Any] | None
    created_at: datetime
    bank_transactions: list[BankStatementTransactionResponse] = Field(default_factory=list)
    accounting_entries: list[AccountingEntryResponse] = Field(default_factory=list)


class AutoMatchRequest(BaseModel):
    statement_id: uuid.UUID
    max_date_diff_days: int = Field(default=35, ge=1, le=120)
    min_confidence: float = Field(default=0.78, ge=0.5, le=0.99)


class ManualMatchRequest(BaseModel):
    statement_id: uuid.UUID | None = None
    bank_transaction_ids: list[uuid.UUID] = Field(min_length=1)
    accounting_entry_ids: list[uuid.UUID] = Field(min_length=1)
    bank_ledger_name: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=500)


class MatchDecisionRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=500)


class SettlementVoucherPrepareRequest(BaseModel):
    bank_ledger_name: str | None = Field(default=None, max_length=255)
    party_ledger_name: str | None = Field(default=None, max_length=255)
    assigned_reviewer_id: uuid.UUID | None = None
    assigned_checker_id: uuid.UUID | None = None
    narration: str | None = Field(default=None, max_length=500)


class ReconciliationWorkspaceResponse(BaseModel):
    statement: BankStatementImportResponse | None
    bank_transactions: list[BankStatementTransactionResponse]
    accounting_entries: list[AccountingEntryResponse]
    matches: list[ReconciliationMatchResponse]
    summary: dict[str, Any]
