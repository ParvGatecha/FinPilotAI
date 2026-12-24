"""SQLAlchemy models for multi-tenant Bank Reconciliation, matches, and settlement vouchers."""

import enum
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class ReconciliationRunStatus(enum.StrEnum):
    """Lifecycle status of an imported bank statement reconciliation batch."""

    UPLOADED = "uploaded"
    MATCHED = "matched"
    IN_REVIEW = "in_review"
    COMPLETED = "completed"


class BankStatementDirection(enum.StrEnum):
    """Cash flow direction of a bank line or accounting entry."""

    CREDIT = "credit"
    DEBIT = "debit"


class ReconciliationMatchType(enum.StrEnum):
    """Supported reconciliation cardinality types."""

    ONE_TO_ONE = "one_to_one"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_ONE = "many_to_one"


class ReconciliationMatchStatus(enum.StrEnum):
    """Human-in-the-loop lifecycle states for a proposed or manual match."""

    SUGGESTED = "suggested"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SETTLEMENT_DRAFTED = "settlement_drafted"
    PENDING_REVIEWER = "pending_reviewer"
    PENDING_CHECKER = "pending_checker"
    APPROVED = "approved"
    POSTED = "posted"
    FAILED = "failed"


class BankStatementImport(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Uploaded XLSX/CSV/PDF bank statement header record."""

    __tablename__ = "bank_statement_imports"

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tally_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    bank_ledger_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_format: Mapped[str] = mapped_column(String(16), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    total_transactions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matched_transactions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unmatched_transactions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_transactions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    status: Mapped[ReconciliationRunStatus] = mapped_column(
        Enum(ReconciliationRunStatus, name="reconciliation_run_status", native_enum=False),
        nullable=False,
        default=ReconciliationRunStatus.UPLOADED,
        index=True,
    )
    summary_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class BankStatementTransaction(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Normalized bank statement transaction extracted from XLSX, CSV, or PDF."""

    __tablename__ = "bank_statement_transactions"

    statement_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("bank_statement_imports.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    reference_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    utr_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    invoice_reference: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    extracted_party_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    direction: Mapped[BankStatementDirection] = mapped_column(
        Enum(BankStatementDirection, name="bank_statement_direction", native_enum=False),
        nullable=False,
        index=True,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    running_balance: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    raw_row: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    is_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    duplicate_of_txn_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    reconciliation_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unmatched", index=True
    )
    matched_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )


class AccountingReconciliationEntry(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Tally invoice, bill, payment, or receipt entry normalized for reconciliation."""

    __tablename__ = "accounting_reconciliation_entries"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "tally_connection_id",
            "external_key",
            name="uq_recon_entry_org_conn_extkey",
        ),
    )

    tally_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tally_voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    external_key: Mapped[str] = mapped_column(String(255), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    expected_direction: Mapped[BankStatementDirection] = mapped_column(
        Enum(BankStatementDirection, name="bank_statement_direction", native_enum=False),
        nullable=False,
        index=True,
    )
    entry_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    voucher_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    reference_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    party_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    narration: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    matched_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    reconciliation_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unmatched", index=True
    )


class ReconciliationMatch(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Explainable automatic or manual reconciliation match linking bank & Tally entries."""

    __tablename__ = "reconciliation_matches"

    statement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("bank_statement_imports.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    match_type: Mapped[ReconciliationMatchType] = mapped_column(
        Enum(ReconciliationMatchType, name="reconciliation_match_type", native_enum=False),
        nullable=False,
        index=True,
    )
    match_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="automatic")
    status: Mapped[ReconciliationMatchStatus] = mapped_column(
        Enum(ReconciliationMatchStatus, name="reconciliation_match_status", native_enum=False),
        nullable=False,
        default=ReconciliationMatchStatus.SUGGESTED,
        index=True,
    )
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    explanation: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    bank_total_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    accounting_total_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    amount_difference: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    date_difference_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_partial_payment: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    bank_ledger_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tally_voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    workflow_instance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflow_instances.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    posting_result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ReconciliationMatchBankLink(UUIDPrimaryKeyMixin, TenantScopedMixin, Base):
    """Join link between a ReconciliationMatch and one or more BankStatementTransactions."""

    __tablename__ = "reconciliation_match_bank_links"

    match_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("reconciliation_matches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    bank_transaction_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("bank_statement_transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    allocated_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)


class ReconciliationMatchEntryLink(UUIDPrimaryKeyMixin, TenantScopedMixin, Base):
    """Join link between a ReconciliationMatch and one or more AccountingReconciliationEntries."""

    __tablename__ = "reconciliation_match_entry_links"

    match_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("reconciliation_matches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    accounting_entry_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounting_reconciliation_entries.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    allocated_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
