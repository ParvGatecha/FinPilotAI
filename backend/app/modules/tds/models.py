"""SQLAlchemy models for versioned TDS rules, invoice entries, monthly summaries, and reminders."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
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
from app.modules.accounting.models import IngestionChannelType


class TdsDeductionStatus(enum.StrEnum):
    """Comparison outcome between deterministic TDS rule computation and Tally booking."""

    DEDUCTED = "deducted"
    MISSING_TDS = "missing_tds"
    SHORT_DEDUCTED = "short_deducted"
    EXCESS_DEDUCTED = "excess_deducted"
    NOT_APPLICABLE = "not_applicable"
    DUPLICATE = "duplicate"


class TdsVerificationStatus(enum.StrEnum):
    """Authorized accountant sign-off status for TDS liabilities."""

    PENDING_VERIFICATION = "pending_verification"
    VERIFIED = "verified"
    REJECTED = "rejected"


class TdsPaymentStatus(enum.StrEnum):
    """Statutory TDS remittance status tracked against Tally payment vouchers and challans."""

    UNPAID = "unpaid"
    PARTIALLY_PAID = "partially_paid"
    PAYMENT_RECORDED_TALLY = "payment_recorded_tally"
    PAID = "paid"
    OVERDUE = "overdue"


class TdsReminderStatus(enum.StrEnum):
    """Lifecycle states for scheduled TDS payment reminders."""

    SCHEDULED = "scheduled"
    SENT = "sent"
    CANCELLED_PAID = "cancelled_paid"
    CANCELLED_MANUAL = "cancelled_manual"


class TdsRule(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Versioned, effective-dated TDS business rule with explicit thresholds and conditions."""

    __tablename__ = "tds_rules"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "rule_code",
            "version",
            name="uq_tds_rule_org_code_ver",
        ),
    )

    rule_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    section_code: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    effective_from: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)

    rate_percent: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    higher_rate_no_pan_percent: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)
    single_transaction_threshold: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    annual_cumulative_threshold: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    due_day_of_next_month: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    march_due_day: Mapped[int] = mapped_column(Integer, nullable=False, default=30)

    conditions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    superseded_by_rule_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tds_rules.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )


class TdsMonthlySummary(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Monthly aggregated TDS working, verification sign-off, due date, and payment state."""

    __tablename__ = "tds_monthly_summaries"
    __table_args__ = (
        UniqueConstraint("organization_id", "period_month", name="uq_tds_monthly_org_period"),
    )

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    financial_year: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    period_month: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    payment_due_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    total_invoices_scanned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invoices_with_tds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invoices_missing_tds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_invoices_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    total_taxable_base: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_computed_tds: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_tally_deducted_tds: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_shortfall_tds: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_paid_tds: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    section_breakdown: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )

    verification_status: Mapped[TdsVerificationStatus] = mapped_column(
        Enum(TdsVerificationStatus, name="tds_verification_status", native_enum=False),
        nullable=False,
        default=TdsVerificationStatus.PENDING_VERIFICATION,
        index=True,
    )
    verified_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    payment_status: Mapped[TdsPaymentStatus] = mapped_column(
        Enum(TdsPaymentStatus, name="tds_payment_status", native_enum=False),
        nullable=False,
        default=TdsPaymentStatus.UNPAID,
        index=True,
    )
    payment_recorded_in_tally: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    matched_tally_payment_voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    challan_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bsr_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    paid_confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    paid_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class TdsInvoiceEntry(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Invoice-level TDS evaluation comparing Tally vouchers against versioned TDS rules."""

    __tablename__ = "tds_invoice_entries"
    __table_args__ = (
        UniqueConstraint("organization_id", "tally_voucher_id", name="uq_tds_invoice_org_voucher"),
    )

    monthly_summary_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tds_monthly_summaries.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tally_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tally_voucher_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tds_rule_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tds_rules.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    invoice_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    period_month: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    financial_year: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    party_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    party_pan: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payee_type: Mapped[str] = mapped_column(String(32), nullable=False, default="company")
    expense_ledger_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    matched_section_code: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    matched_rule_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    matched_rule_version: Mapped[int | None] = mapped_column(Integer, nullable=True)

    gross_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    gst_excluded_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    taxable_base_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    applicable_rate_percent: Mapped[Decimal] = mapped_column(
        Numeric(8, 4), nullable=False, default=Decimal("0.0000")
    )
    threshold_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)

    computed_tds_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    tally_deducted_tds_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    tally_tds_ledger_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    variance_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    deduction_status: Mapped[TdsDeductionStatus] = mapped_column(
        Enum(TdsDeductionStatus, name="tds_deduction_status", native_enum=False),
        nullable=False,
        index=True,
    )
    is_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    duplicate_of_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tds_invoice_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    duplicate_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payment_due_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    verification_status: Mapped[TdsVerificationStatus] = mapped_column(
        Enum(TdsVerificationStatus, name="tds_verification_status", native_enum=False),
        nullable=False,
        default=TdsVerificationStatus.PENDING_VERIFICATION,
        index=True,
    )
    verified_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class TdsPaymentReminder(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Scheduled TDS statutory remittance reminder with dedup & auto-stop when paid in Tally."""

    __tablename__ = "tds_payment_reminders"
    __table_args__ = (
        UniqueConstraint("organization_id", "dedup_key", name="uq_tds_reminder_org_dedup"),
    )

    monthly_summary_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tds_monthly_summaries.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel: Mapped[IngestionChannelType] = mapped_column(
        Enum(IngestionChannelType, name="ingestion_channel_type", native_enum=False),
        nullable=False,
        index=True,
    )
    recipient: Mapped[str] = mapped_column(String(320), nullable=False)
    reminder_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="upcoming")
    scheduled_for: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    dedup_key: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[TdsReminderStatus] = mapped_column(
        Enum(TdsReminderStatus, name="tds_reminder_status", native_enum=False),
        nullable=False,
        default=TdsReminderStatus.SCHEDULED,
        index=True,
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    delivery_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
