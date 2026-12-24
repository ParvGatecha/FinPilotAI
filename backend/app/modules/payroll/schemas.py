"""Pydantic v2 schemas for employees, salary revisions, attendance, leaves, KYC, & payroll."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.accounting.models import IngestionChannelType
from app.modules.payroll.models import (
    AttendanceStatus,
    KycVerificationStatus,
    LeaveRequestStatus,
    PayrollRunStatus,
)


class EmployeeCreate(BaseModel):
    company_id: uuid.UUID | None = None
    employee_code: str = Field(min_length=2, max_length=64)
    full_name: str = Field(min_length=2, max_length=200)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=32)
    department: str | None = Field(default=None, max_length=120)
    designation: str | None = Field(default=None, max_length=120)
    joining_date: date
    bank_name: str | None = Field(default=None, max_length=150)
    bank_account_number: str | None = Field(default=None, max_length=64)
    bank_ifsc: str | None = Field(default=None, max_length=16)
    bank_account_holder: str | None = Field(default=None, max_length=200)
    pf_enabled: bool = True
    pf_uan: str | None = Field(default=None, max_length=32)
    pf_employee_rate_percent: Decimal = Field(default=Decimal("12.00"), ge=Decimal("0"))
    pf_employer_rate_percent: Decimal = Field(default=Decimal("12.00"), ge=Decimal("0"))
    pf_wage_ceiling: Decimal = Field(default=Decimal("15000.00"), ge=Decimal("0"))
    pf_restrict_to_ceiling: bool = True
    esi_enabled: bool = True
    esi_ip_number: str | None = Field(default=None, max_length=32)
    esi_employee_rate_percent: Decimal = Field(default=Decimal("0.75"), ge=Decimal("0"))
    esi_employer_rate_percent: Decimal = Field(default=Decimal("3.25"), ge=Decimal("0"))
    esi_gross_ceiling: Decimal = Field(default=Decimal("21000.00"), ge=Decimal("0"))
    pt_enabled: bool = True
    pt_state: str = Field(default="Maharashtra", max_length=64)
    pt_monthly_override: Decimal | None = Field(default=None, ge=Decimal("0"))
    annual_paid_leave_quota: Decimal = Field(default=Decimal("18.00"), ge=Decimal("0"))
    paid_leave_balance: Decimal = Field(default=Decimal("2.00"), ge=Decimal("0"))
    basic_salary: Decimal = Field(gt=Decimal("0"))
    hra_amount: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    special_allowance: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    other_allowances: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    other_fixed_deductions: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    tax_rate_percent: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100"))
    work_mode: str = Field(default="hybrid", pattern="^(wfo|wfh|hybrid)$")


class EmployeeUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=32)
    department: str | None = Field(default=None, max_length=120)
    designation: str | None = Field(default=None, max_length=120)
    work_mode: str | None = Field(default=None, pattern="^(wfo|wfh|hybrid)$")
    is_active: bool | None = None
    bank_name: str | None = Field(default=None, max_length=150)
    bank_account_number: str | None = Field(default=None, max_length=64)
    bank_ifsc: str | None = Field(default=None, max_length=16)
    bank_account_holder: str | None = Field(default=None, max_length=200)
    pf_enabled: bool | None = None
    pf_employee_rate_percent: Decimal | None = Field(default=None, ge=Decimal("0"))
    pf_employer_rate_percent: Decimal | None = Field(default=None, ge=Decimal("0"))
    pf_wage_ceiling: Decimal | None = Field(default=None, ge=Decimal("0"))
    pf_restrict_to_ceiling: bool | None = None
    esi_enabled: bool | None = None
    esi_employee_rate_percent: Decimal | None = Field(default=None, ge=Decimal("0"))
    esi_employer_rate_percent: Decimal | None = Field(default=None, ge=Decimal("0"))
    esi_gross_ceiling: Decimal | None = Field(default=None, ge=Decimal("0"))
    pt_enabled: bool | None = None
    pt_state: str | None = Field(default=None, max_length=64)
    pt_monthly_override: Decimal | None = Field(default=None, ge=Decimal("0"))
    tax_rate_percent: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    paid_leave_balance: Decimal | None = Field(default=None, ge=Decimal("0"))
    basic_salary: Decimal | None = Field(default=None, gt=Decimal("0"))
    hra_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    special_allowance: Decimal | None = Field(default=None, ge=Decimal("0"))
    other_allowances: Decimal | None = Field(default=None, ge=Decimal("0"))
    other_fixed_deductions: Decimal | None = Field(default=None, ge=Decimal("0"))


class SalaryRevisionCreate(BaseModel):
    effective_from: date
    basic_salary: Decimal = Field(gt=Decimal("0"))
    hra_amount: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    special_allowance: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    other_allowances: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    other_fixed_deductions: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    reason: str | None = Field(default=None, max_length=255)


class EmployeeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    employee_code: str
    full_name: str
    email: str | None
    phone: str | None
    department: str | None
    designation: str | None
    joining_date: date
    is_active: bool
    work_mode: str = "hybrid"
    bank_name: str | None
    bank_account_number: str | None
    bank_ifsc: str | None
    bank_account_holder: str | None = None
    pf_enabled: bool
    pf_employee_rate_percent: Decimal
    pf_employer_rate_percent: Decimal
    pf_wage_ceiling: Decimal
    pf_restrict_to_ceiling: bool
    esi_enabled: bool
    esi_employee_rate_percent: Decimal
    esi_employer_rate_percent: Decimal
    esi_gross_ceiling: Decimal
    pt_enabled: bool
    pt_state: str
    pt_monthly_override: Decimal | None
    tax_rate_percent: Decimal = Decimal("0.000")
    paid_leave_balance: Decimal
    basic_salary: Decimal
    hra_amount: Decimal
    special_allowance: Decimal
    other_allowances: Decimal
    other_fixed_deductions: Decimal
    kyc_status: KycVerificationStatus
    kyc_provider: str | None
    kyc_reference_id: str | None
    kyc_verified_name: str | None


class DigiLockerInitiateRequest(BaseModel):
    redirect_uri: str = Field(min_length=5, max_length=500)


class DigiLockerCallbackRequest(BaseModel):
    authorization_code: str = Field(min_length=3, max_length=500)
    code_verifier: str | None = Field(default=None, max_length=200)


class AttendanceCorrectionRequest(BaseModel):
    employee_id: uuid.UUID
    attendance_date: date
    status: AttendanceStatus
    hours_worked: Decimal = Field(default=Decimal("8.00"), ge=Decimal("0"), le=Decimal("24"))
    work_mode: str = Field(default="wfo", pattern="^(wfo|wfh|hybrid)$")
    remarks: str | None = Field(default=None, max_length=1000)


class AttendanceRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    employee_id: uuid.UUID
    employee_code: str | None = None
    employee_name: str | None = None
    attendance_date: date
    status: AttendanceStatus
    source: str
    work_mode: str = "wfo"
    hours_worked: Decimal
    is_manual_correction: bool
    remarks: str | None


class LeaveRequestCreate(BaseModel):
    employee_id: uuid.UUID
    start_date: date
    end_date: date
    leave_type: str = Field(default="paid_leave", pattern="^(paid_leave|unpaid_leave)$")
    reason: str | None = Field(default=None, max_length=1000)


class LeaveDecisionRequest(BaseModel):
    approve: bool = True


class LeaveRequestResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    employee_id: uuid.UUID
    start_date: date
    end_date: date
    leave_type: str
    days_count: Decimal
    reason: str | None
    status: LeaveRequestStatus


class PayrollRunCreate(BaseModel):
    pay_period: str = Field(pattern=r"^\d{4}-\d{2}$")
    run_date: date | None = None
    company_id: uuid.UUID | None = None
    tally_connection_id: uuid.UUID | None = None
    submit_for_approval: bool = True
    assigned_reviewer_id: uuid.UUID | None = None
    assigned_checker_id: uuid.UUID | None = None


class PayrollApprovalActionRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=1000)
    reason: str | None = Field(default=None, max_length=1000)


class PayslipNotifyRequest(BaseModel):
    channel: IngestionChannelType = IngestionChannelType.EMAIL


class PayslipResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    payroll_run_id: uuid.UUID
    employee_id: uuid.UUID
    pay_period: str
    employee_code: str
    employee_name: str
    calendar_days: int
    working_days: Decimal
    paid_leave_days: Decimal
    unpaid_leave_days: Decimal
    payable_days: Decimal
    basic_earned: Decimal
    hra_earned: Decimal
    special_allowance_earned: Decimal
    other_allowances_earned: Decimal
    gross_salary: Decimal
    leave_deduction_amount: Decimal
    pf_employee: Decimal
    pf_employer: Decimal
    esi_employee: Decimal
    esi_employer: Decimal
    professional_tax: Decimal
    other_deductions: Decimal
    total_deductions: Decimal
    net_salary: Decimal
    calculation_notes: dict[str, Any]
    notification_sent: bool


class PayrollRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    pay_period: str
    run_date: date
    tally_voucher_id: uuid.UUID | None
    workflow_instance_id: uuid.UUID | None
    total_employees: int
    total_gross_salary: Decimal
    total_pf_employee: Decimal
    total_pf_employer: Decimal
    total_esi_employee: Decimal
    total_esi_employer: Decimal
    total_professional_tax: Decimal
    total_deductions: Decimal
    total_net_salary: Decimal
    salary_voucher_preview: dict[str, Any]
    status: PayrollRunStatus
    posting_result: dict[str, Any] | None
    payslips: list[PayslipResponse] = Field(default_factory=list)
    created_at: datetime


class PayslipUpdate(BaseModel):
    payable_days: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("31"))
    paid_leave_days: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("31"))
    unpaid_leave_days: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("31"))
    basic_earned: Decimal | None = Field(default=None, ge=Decimal("0"))
    hra_earned: Decimal | None = Field(default=None, ge=Decimal("0"))
    special_allowance_earned: Decimal | None = Field(default=None, ge=Decimal("0"))
    other_allowances_earned: Decimal | None = Field(default=None, ge=Decimal("0"))
    pf_employee: Decimal | None = Field(default=None, ge=Decimal("0"))
    pf_employer: Decimal | None = Field(default=None, ge=Decimal("0"))
    esi_employee: Decimal | None = Field(default=None, ge=Decimal("0"))
    esi_employer: Decimal | None = Field(default=None, ge=Decimal("0"))
    professional_tax: Decimal | None = Field(default=None, ge=Decimal("0"))
    other_deductions: Decimal | None = Field(default=None, ge=Decimal("0"))
    override_reason: str | None = Field(default=None, max_length=500)


class TimeTrackerConfigUpsert(BaseModel):
    provider: str = Field(default="clockify", min_length=2, max_length=64)
    is_enabled: bool = True
    api_base_url: str | None = Field(default=None, max_length=500)
    workspace_id: str | None = Field(default=None, max_length=128)
    api_key: str | None = Field(default=None, max_length=256)
    webhook_secret: str | None = Field(default=None, max_length=256)
    default_wfh_tag: str = Field(default="remote", min_length=1, max_length=64)


class TimeTrackerConfigResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    provider: str
    is_enabled: bool
    api_base_url: str | None
    workspace_id: str | None
    has_api_key: bool
    default_wfh_tag: str
    last_synced_at: datetime | None
    last_sync_count: int
    last_sync_error: str | None


class TimeTrackerEntryInput(BaseModel):
    employee_code: str | None = None
    email: str | None = None
    attendance_date: date
    hours_worked: Decimal = Field(default=Decimal("8.00"), ge=Decimal("0"), le=Decimal("24"))
    work_mode: str = Field(default="wfh", max_length=32)
    status: AttendanceStatus | None = None
    remarks: str | None = Field(default=None, max_length=500)


class TimeTrackerSyncRequest(BaseModel):
    from_date: date | None = None
    to_date: date | None = None
    entries: list[TimeTrackerEntryInput] = Field(default_factory=list)


class TimeTrackerWebhookPayload(BaseModel):
    provider: str = Field(default="custom_webhook", max_length=64)
    entries: list[TimeTrackerEntryInput] = Field(min_length=1)


class PayrollDemoSeedResponse(BaseModel):
    employees_created: int
    attendance_records_seeded: int
    leave_requests_seeded: int
    payroll_run_id: uuid.UUID
    pay_period: str


class PayrollDashboardResponse(BaseModel):
    employees_count: int
    employees: list[EmployeeResponse]
    leave_requests: list[LeaveRequestResponse]
    runs: list[PayrollRunResponse]
    attendance_records: list[AttendanceRecordResponse] = Field(default_factory=list)
    time_tracker_config: TimeTrackerConfigResponse | None = None
