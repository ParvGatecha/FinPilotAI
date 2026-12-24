"""SQLAlchemy models for Receivables/Payables Aging, Payments, and Scheduled Reminders."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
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


class AgingSide(enum.StrEnum):
    """Accounts Receivable (customer) vs Accounts Payable (vendor)."""

    RECEIVABLE = "receivable"
    PAYABLE = "payable"


class AgingBucket(enum.StrEnum):
    """Standard 5-tier aging categorization."""

    NOT_DUE = "not_due"
    DAYS_0_30 = "0_30"
    DAYS_31_60 = "31_60"
    DAYS_61_90 = "61_90"
    ABOVE_90 = "above_90"


class ReminderStatus(enum.StrEnum):
    """Lifecycle states for scheduled customer/vendor payment reminders."""

    SCHEDULED = "scheduled"
    SENT = "sent"
    CANCELLED_PAID = "cancelled_paid"
    CANCELLED_MANUAL = "cancelled_manual"


class AgingInvoiceRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Normalized outstanding or settled Tally sales/purchase invoice with aging metrics."""

    __tablename__ = "aging_invoices"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "side",
            "invoice_number",
            "party_name",
            name="uq_aging_invoice_org_side_num_party",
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
    side: Mapped[AgingSide] = mapped_column(
        Enum(AgingSide, name="aging_side", native_enum=False),
        nullable=False,
        index=True,
    )
    party_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    invoice_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    payment_terms_text: Mapped[str] = mapped_column(String(64), nullable=False, default="Net 30")
    payment_terms_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    due_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    original_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    paid_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    outstanding_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open", index=True)
    source_narration: Mapped[str | None] = mapped_column(Text, nullable=True)


class AgingPaymentRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Synced Tally Receipt or Payment record applied against AR/AP invoices."""

    __tablename__ = "aging_payments"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "side",
            "voucher_reference",
            name="uq_aging_payment_org_side_ref",
        ),
    )

    tally_voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    side: Mapped[AgingSide] = mapped_column(
        Enum(AgingSide, name="aging_side", native_enum=False),
        nullable=False,
        index=True,
    )
    party_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    voucher_reference: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    allocated_invoice_numbers: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    narration: Mapped[str | None] = mapped_column(Text, nullable=True)


class PaymentReminderSchedule(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Scheduled Email or WhatsApp Business payment reminder with dedup & auto-stop."""

    __tablename__ = "payment_reminder_schedules"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "dedup_key",
            name="uq_payment_reminder_org_dedup",
        ),
    )

    aging_invoice_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("aging_invoices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel: Mapped[IngestionChannelType] = mapped_column(
        Enum(IngestionChannelType, name="ingestion_channel_type", native_enum=False),
        nullable=False,
        index=True,
    )
    recipient: Mapped[str] = mapped_column(String(320), nullable=False)
    reminder_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="overdue")
    scheduled_for: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[ReminderStatus] = mapped_column(
        Enum(ReminderStatus, name="reminder_status", native_enum=False),
        nullable=False,
        default=ReminderStatus.SCHEDULED,
        index=True,
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    delivery_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
