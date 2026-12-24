"""Database models for Tally Prime integration, masters, vouchers, sync jobs, and logs."""

import enum
import uuid
from datetime import UTC, date, datetime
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


class TallyConnectionStatus(enum.StrEnum):
    """Health and lifecycle state of a registered Tally Windows agent."""

    REGISTERED = "registered"
    ONLINE = "online"
    DEGRADED = "degraded"
    OFFLINE = "offline"
    REVOKED = "revoked"


class TallyCommandType(enum.StrEnum):
    """Strict allowlist of operations executable by the local Tally agent."""

    FETCH_COMPANY_INFO = "fetch_company_info"
    FETCH_CHART_OF_ACCOUNTS = "fetch_chart_of_accounts"
    FETCH_LEDGERS = "fetch_ledgers"
    FETCH_GROUPS = "fetch_groups"
    FETCH_STOCK_ITEMS = "fetch_stock_items"
    FETCH_SALES_VOUCHERS = "fetch_sales_vouchers"
    FETCH_PURCHASE_VOUCHERS = "fetch_purchase_vouchers"
    FETCH_JOURNAL_VOUCHERS = "fetch_journal_vouchers"
    FETCH_PAYMENT_VOUCHERS = "fetch_payment_vouchers"
    FETCH_RECEIPT_VOUCHERS = "fetch_receipt_vouchers"
    FETCH_OUTSTANDING_RECEIVABLES = "fetch_outstanding_receivables"
    FETCH_OUTSTANDING_PAYABLES = "fetch_outstanding_payables"

    POST_SALES_VOUCHER = "post_sales_voucher"
    POST_PURCHASE_VOUCHER = "post_purchase_voucher"
    POST_JOURNAL_VOUCHER = "post_journal_voucher"
    POST_PAYMENT_VOUCHER = "post_payment_voucher"
    POST_RECEIPT_VOUCHER = "post_receipt_voucher"
    POST_CREDIT_NOTE = "post_credit_note"
    POST_DEBIT_NOTE = "post_debit_note"
    CREATE_LEDGER = "create_ledger"


class TallyVoucherType(enum.StrEnum):
    """Supported Tally voucher categories."""

    SALES = "Sales"
    PURCHASE = "Purchase"
    JOURNAL = "Journal"
    PAYMENT = "Payment"
    RECEIPT = "Receipt"
    CREDIT_NOTE = "Credit Note"
    DEBIT_NOTE = "Debit Note"


VOUCHER_TYPE_TO_COMMAND: dict[TallyVoucherType, TallyCommandType] = {
    TallyVoucherType.SALES: TallyCommandType.POST_SALES_VOUCHER,
    TallyVoucherType.PURCHASE: TallyCommandType.POST_PURCHASE_VOUCHER,
    TallyVoucherType.JOURNAL: TallyCommandType.POST_JOURNAL_VOUCHER,
    TallyVoucherType.PAYMENT: TallyCommandType.POST_PAYMENT_VOUCHER,
    TallyVoucherType.RECEIPT: TallyCommandType.POST_RECEIPT_VOUCHER,
    TallyVoucherType.CREDIT_NOTE: TallyCommandType.POST_CREDIT_NOTE,
    TallyVoucherType.DEBIT_NOTE: TallyCommandType.POST_DEBIT_NOTE,
}

WRITE_COMMANDS: frozenset[TallyCommandType] = frozenset(VOUCHER_TYPE_TO_COMMAND.values())


class TallyJobStatus(enum.StrEnum):
    """Execution states for queued Tally read/write jobs."""

    QUEUED = "queued"
    DISPATCHED = "dispatched"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"


class TallyVoucherPostingStatus(enum.StrEnum):
    """Lifecycle states for Tally voucher records."""

    SYNCED = "synced"
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    QUEUED = "queued"
    POSTED = "posted"
    FAILED = "failed"


class TallyConnection(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Registered local Tally Prime connector belonging to an organization."""

    __tablename__ = "tally_connections"

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    tally_company_name: Mapped[str | None] = mapped_column(String(250), nullable=True)
    tally_company_guid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tally_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_hostname: Mapped[str | None] = mapped_column(String(200), nullable=True)
    agent_token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[TallyConnectionStatus] = mapped_column(
        Enum(TallyConnectionStatus, name="tally_connection_status", native_enum=False),
        nullable=False,
        default=TallyConnectionStatus.REGISTERED,
        index=True,
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class TallyMasterRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Synced Tally master entities (company, groups, ledgers, stock items)."""

    __tablename__ = "tally_masters"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "master_type",
            "name",
            name="uq_tally_master_conn_type_name",
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    master_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    parent_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    guid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    gstin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_revenue: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    opening_balance: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    raw_data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class TallyVoucher(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Inbound synced or outbound validated Tally accounting voucher."""

    __tablename__ = "tally_vouchers"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "connection_id",
            "direction",
            "external_reference",
            name="uq_tally_voucher_org_conn_dir_extref",
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    voucher_type: Mapped[TallyVoucherType] = mapped_column(
        Enum(TallyVoucherType, name="tally_voucher_type", native_enum=False),
        nullable=False,
        index=True,
    )
    voucher_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_reference: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    voucher_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    party_ledger_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    narration: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    gst_applicable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    party_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    place_of_supply: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    sgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    igst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    entries: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("approval_requests.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    posting_status: Mapped[TallyVoucherPostingStatus] = mapped_column(
        Enum(TallyVoucherPostingStatus, name="tally_voucher_posting_status", native_enum=False),
        nullable=False,
        default=TallyVoucherPostingStatus.DRAFT,
        index=True,
    )
    tally_guid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tally_master_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TallySyncJob(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Authenticated command queue polled by the outbound local Windows agent."""

    __tablename__ = "tally_sync_jobs"

    connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    operation: Mapped[TallyCommandType] = mapped_column(
        Enum(TallyCommandType, name="tally_command_type", native_enum=False),
        nullable=False,
        index=True,
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[TallyJobStatus] = mapped_column(
        Enum(TallyJobStatus, name="tally_job_status", native_enum=False),
        nullable=False,
        default=TallyJobStatus.QUEUED,
        index=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    external_reference: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("approval_requests.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    xml_payload: Mapped[str] = mapped_column(Text, nullable=False)
    result_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TallyIntegrationLog(UUIDPrimaryKeyMixin, TenantScopedMixin, Base):
    """Structured integration log entries persisted for observability and troubleshooting."""

    __tablename__ = "tally_integration_logs"

    connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_sync_jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO", index=True)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    operation: Mapped[str | None] = mapped_column(String(80), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
        index=True,
    )
