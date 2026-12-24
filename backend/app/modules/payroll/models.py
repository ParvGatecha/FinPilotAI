"""SQLAlchemy models for employees, revisions, attendance, leaves, payroll runs, & payslips."""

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


class AttendanceStatus(enum.StrEnum):
    """Daily attendance and leave classification."""

    PRESENT = "present"
    ABSENT = "absent"
    HALF_DAY = "half_day"
    PAID_LEAVE = "paid_leave"
    UNPAID_LEAVE = "unpaid_leave"
    HOLIDAY = "holiday"
    WEEKLY_OFF = "weekly_off"


class LeaveRequestStatus(enum.StrEnum):
    """HR leave approval workflow states."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class KycVerificationStatus(enum.StrEnum):
    """Authorized DigiLocker KYC status without collecting/storing Aadhaar numbers."""

    NOT_INITIATED = "not_initiated"
    CONSENT_PENDING = "consent_pending"
    VERIFIED = "verified"
    FAILED = "failed"


class PayrollRunStatus(enum.StrEnum):
    """Lifecycle states for monthly payroll runs and salary voucher posting."""

    DRAFT = "draft"
    PENDING_REVIEWER = "pending_reviewer"
    PENDING_CHECKER = "pending_checker"
    APPROVED = "approved"
    POSTED = "posted"
    REJECTED = "rejected"
    FAILED = "failed"


class PayrollEmployee(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Employee profile, joining date, bank info, statutory PF/ESI/PT config, & DigiLocker token."""

    __tablename__ = "payroll_employees"
    __table_args__ = (
        UniqueConstraint("organization_id", "employee_code", name="uq_payroll_emp_org_code"),
    )

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    employee_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    department: Mapped[str | None] = mapped_column(String(120), nullable=True)
    designation: Mapped[str | None] = mapped_column(String(120), nullable=True)
    joining_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    exit_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    # Bank Details for Salary Disbursement
    bank_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    bank_account_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bank_ifsc: Mapped[str | None] = mapped_column(String(16), nullable=True)
    bank_account_holder: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # Statutory Configuration: PF
    pf_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    pf_uan: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pf_employee_rate_percent: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, default=Decimal("12.000")
    )
    pf_employer_rate_percent: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, default=Decimal("12.000")
    )
    pf_wage_ceiling: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("15000.0000")
    )
    pf_restrict_to_ceiling: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Statutory Configuration: ESI
    esi_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    esi_ip_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    esi_employee_rate_percent: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, default=Decimal("0.750")
    )
    esi_employer_rate_percent: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, default=Decimal("3.250")
    )
    esi_gross_ceiling: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("21000.0000")
    )

    # Statutory Configuration: Professional Tax
    pt_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    pt_state: Mapped[str] = mapped_column(String(64), nullable=False, default="Maharashtra")
    pt_monthly_override: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)

    # Leave Policy & Balances
    annual_paid_leave_quota: Mapped[Decimal] = mapped_column(
        Numeric(6, 2), nullable=False, default=Decimal("18.00")
    )
    paid_leave_balance: Mapped[Decimal] = mapped_column(
        Numeric(6, 2), nullable=False, default=Decimal("1.50")
    )

    # Base Salary Structure Snapshot (versioned changes tracked in PayrollSalaryRevision)
    basic_salary: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    hra_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    special_allowance: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    other_allowances: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    other_fixed_deductions: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    tax_rate_percent: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, default=Decimal("0.000")
    )
    work_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="hybrid")

    # Authorized DigiLocker KYC Abstraction (NO Aadhaar number collected or stored)
    kyc_status: Mapped[KycVerificationStatus] = mapped_column(
        Enum(KycVerificationStatus, name="kyc_verification_status", native_enum=False),
        nullable=False,
        default=KycVerificationStatus.NOT_INITIATED,
    )
    kyc_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kyc_reference_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    kyc_verified_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    kyc_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PayrollSalaryRevision(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Effective-dated salary revision history supporting mid-year increments."""

    __tablename__ = "payroll_salary_revisions"

    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payroll_employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    effective_from: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    basic_salary: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    hra_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    special_allowance: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    other_allowances: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    other_fixed_deductions: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    tax_rate_percent: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, default=Decimal("0.000")
    )
    work_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="hybrid")
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )


class PayrollAttendanceRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Daily employee attendance from CSV, Excel, Biometric adapter, HR edits, or leaves."""

    __tablename__ = "payroll_attendance_records"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "employee_id",
            "attendance_date",
            name="uq_payroll_att_org_emp_date",
        ),
    )

    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payroll_employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    attendance_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    status: Mapped[AttendanceStatus] = mapped_column(
        Enum(AttendanceStatus, name="attendance_status", native_enum=False),
        nullable=False,
        default=AttendanceStatus.PRESENT,
        index=True,
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual_hr")
    work_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="wfo")
    hours_worked: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("8.00")
    )
    is_manual_correction: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    corrected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)


class PayrollLeaveRequest(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Employee leave requests integrated into monthly attendance & paid/unpaid leave rules."""

    __tablename__ = "payroll_leave_requests"

    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payroll_employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    leave_type: Mapped[str] = mapped_column(String(32), nullable=False, default="paid_leave")
    days_count: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[LeaveRequestStatus] = mapped_column(
        Enum(LeaveRequestStatus, name="leave_request_status", native_enum=False),
        nullable=False,
        default=LeaveRequestStatus.PENDING,
        index=True,
    )
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PayrollRun(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Monthly payroll calculation batch, approval workflow link, & Tally salary journal."""

    __tablename__ = "payroll_runs"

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
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )

    pay_period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    run_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_employees: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_gross_salary: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_pf_employee: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_pf_employer: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_esi_employee: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_esi_employer: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_professional_tax: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_deductions: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_net_salary: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    salary_voucher_preview: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    status: Mapped[PayrollRunStatus] = mapped_column(
        Enum(PayrollRunStatus, name="payroll_run_status", native_enum=False),
        nullable=False,
        default=PayrollRunStatus.DRAFT,
        index=True,
    )
    posting_result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class PayrollPayslip(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Calculated employee-level monthly payslip breakdown."""

    __tablename__ = "payroll_payslips"
    __table_args__ = (
        UniqueConstraint("payroll_run_id", "employee_id", name="uq_payroll_payslip_run_emp"),
    )

    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payroll_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payroll_employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    pay_period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    employee_code: Mapped[str] = mapped_column(String(64), nullable=False)
    employee_name: Mapped[str] = mapped_column(String(200), nullable=False)

    calendar_days: Mapped[int] = mapped_column(Integer, nullable=False)
    working_days: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    paid_leave_days: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    unpaid_leave_days: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    payable_days: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)

    basic_earned: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    hra_earned: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    special_allowance_earned: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    other_allowances_earned: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    gross_salary: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    leave_deduction_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)

    pf_employee: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    pf_employer: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    esi_employee: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    esi_employer: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    professional_tax: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    other_deductions: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    total_deductions: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    net_salary: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)

    calculation_notes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    notification_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PayrollTimeTrackerConfig(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Per-organization time-tracking software integration (Clockify/Toggl/Hubstaff/Webhook)."""

    __tablename__ = "payroll_time_tracker_configs"
    __table_args__ = (UniqueConstraint("organization_id", name="uq_payroll_tracker_org"),)

    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="clockify")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    api_base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    encrypted_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    default_wfh_tag: Mapped[str] = mapped_column(String(64), nullable=False, default="remote")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
