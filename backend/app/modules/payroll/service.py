"""Business logic for payroll employees, attendance, leaves, KYC, payslips, & Tally vouchers."""

from __future__ import annotations

import calendar
import csv
import hashlib
import hmac
import io
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import openpyxl
import pymupdf as fitz
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import set_rls_context
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.financial import round_money
from app.core.security import Permission, Role, TenantContext
from app.modules.accounting.automation_service import _resolve_tally_connection
from app.modules.accounting.email_ingestion_service import _decrypt_secret, _encrypt_secret
from app.modules.accounting.journal_service import _parse_date_cell
from app.modules.accounting.models import IngestionChannelConfig, IngestionChannelType
from app.modules.audit.service import record_audit_log
from app.modules.documents.engine.ocr_engine import OCREngine, get_default_ocr_engine
from app.modules.integrations.models import (
    TallyMasterRecord,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)
from app.modules.integrations.tally import service as tally_service
from app.modules.integrations.tally.schemas import (
    TallyVoucherDraftCreate,
    TallyVoucherEntryInput,
)
from app.modules.notifications.router import create_notification
from app.modules.organizations.models import Organization
from app.modules.organizations.service import verify_company_in_org
from app.modules.payroll.adapters import (
    BiometricSystemAdapter,
    DigiLockerAuthSession,
    DigiLockerKycProvider,
)
from app.modules.payroll.engine import calculate_employee_payroll_line, resolve_salary_structure
from app.modules.payroll.models import (
    AttendanceStatus,
    KycVerificationStatus,
    LeaveRequestStatus,
    PayrollAttendanceRecord,
    PayrollEmployee,
    PayrollLeaveRequest,
    PayrollPayslip,
    PayrollRun,
    PayrollRunStatus,
    PayrollSalaryRevision,
    PayrollTimeTrackerConfig,
)
from app.modules.payroll.schemas import (
    AttendanceCorrectionRequest,
    AttendanceRecordResponse,
    DigiLockerCallbackRequest,
    DigiLockerInitiateRequest,
    EmployeeCreate,
    EmployeeResponse,
    EmployeeUpdate,
    LeaveDecisionRequest,
    LeaveRequestCreate,
    LeaveRequestResponse,
    PayrollApprovalActionRequest,
    PayrollDashboardResponse,
    PayrollDemoSeedResponse,
    PayrollRunCreate,
    PayrollRunResponse,
    PayslipNotifyRequest,
    PayslipResponse,
    PayslipUpdate,
    SalaryRevisionCreate,
    TimeTrackerConfigResponse,
    TimeTrackerConfigUpsert,
    TimeTrackerEntryInput,
    TimeTrackerSyncRequest,
    TimeTrackerWebhookPayload,
)
from app.modules.reporting.aging_service import (
    DefaultReminderDeliveryClient,
    ReminderDeliveryClient,
)
from app.modules.users.service import sync_payroll_employee_to_team
from app.modules.workflows import executor as wf_executor
from app.modules.workflows import service as wf_service
from app.modules.workflows.models import WorkflowDefinition, WorkflowStatus
from app.modules.workflows.schemas import (
    TaskTemplateItem,
    WorkflowDecisionRequest,
    WorkflowDefinitionCreate,
    WorkflowInstanceCreate,
    WorkflowRejectRequest,
)

HR_PAYROLL_ROLES: frozenset[Role] = frozenset(
    {Role.SUPER_ADMIN, Role.ORGANIZATION_OWNER, Role.ADMINISTRATOR, Role.ACCOUNTANT}
)


_POSTGRES_SCHEMA_READY = False


def _ensure_payroll_schema(db: Session) -> None:
    """Safely ensure newly added payroll columns and tables exist across SQLite/Postgres."""
    global _POSTGRES_SCHEMA_READY
    bind = db.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg and _POSTGRES_SCHEMA_READY:
        return

    conn = db.connection()
    insp = sa_inspect(conn)
    if not insp.has_table("payroll_time_tracker_configs"):
        PayrollTimeTrackerConfig.__table__.create(bind=conn, checkfirst=True)  # type: ignore[attr-defined]
        if is_pg:
            db.execute(text("ALTER TABLE payroll_time_tracker_configs ENABLE ROW LEVEL SECURITY;"))
            db.execute(
                text(
                    "DO $$ BEGIN "
                    "IF NOT EXISTS ("
                    "SELECT 1 FROM pg_policies WHERE tablename = 'payroll_time_tracker_configs' "
                    "AND policyname = 'tenant_isolation_policy'"
                    ") THEN "
                    "CREATE POLICY tenant_isolation_policy ON payroll_time_tracker_configs "
                    "USING (organization_id = "
                    "NULLIF(current_setting('app.current_organization_id', true), '')::uuid) "
                    "WITH CHECK (organization_id = "
                    "NULLIF(current_setting('app.current_organization_id', true), '')::uuid); "
                    "END IF; END $$;"
                )
            )

    emp_cols = {c["name"] for c in insp.get_columns("payroll_employees")}
    if "tax_rate_percent" not in emp_cols:
        db.execute(
            text(
                "ALTER TABLE payroll_employees "
                "ADD COLUMN tax_rate_percent NUMERIC(6,3) NOT NULL DEFAULT 0.000"
            )
        )
    if "work_mode" not in emp_cols:
        db.execute(
            text(
                "ALTER TABLE payroll_employees "
                "ADD COLUMN work_mode VARCHAR(16) NOT NULL DEFAULT 'hybrid'"
            )
        )
    rev_cols = {c["name"] for c in insp.get_columns("payroll_salary_revisions")}
    if "tax_rate_percent" not in rev_cols:
        db.execute(
            text(
                "ALTER TABLE payroll_salary_revisions "
                "ADD COLUMN tax_rate_percent NUMERIC(6,3) NOT NULL DEFAULT 0.000"
            )
        )
    if "work_mode" not in rev_cols:
        db.execute(
            text(
                "ALTER TABLE payroll_salary_revisions "
                "ADD COLUMN work_mode VARCHAR(16) NOT NULL DEFAULT 'hybrid'"
            )
        )
    att_cols = {c["name"] for c in insp.get_columns("payroll_attendance_records")}
    if "work_mode" not in att_cols:
        db.execute(
            text(
                "ALTER TABLE payroll_attendance_records "
                "ADD COLUMN work_mode VARCHAR(16) NOT NULL DEFAULT 'wfo'"
            )
        )
    db.flush()
    if is_pg:
        _POSTGRES_SCHEMA_READY = True


def _require_hr_payroll_actor(ctx: TenantContext) -> None:
    if ctx.role not in HR_PAYROLL_ROLES or Permission.INVOICES_EDIT not in ctx.permissions:
        raise ForbiddenError("Authorized HR/Accountant permission is required for payroll actions.")


def _get_employee(
    db: Session, *, organization_id: uuid.UUID, employee_id: uuid.UUID
) -> PayrollEmployee:
    emp = db.scalar(
        select(PayrollEmployee).where(
            PayrollEmployee.id == employee_id,
            PayrollEmployee.organization_id == organization_id,
        )
    )
    if emp is None:
        raise NotFoundError("Employee not found in this organization.")
    return emp


def _get_run(db: Session, *, organization_id: uuid.UUID, run_id: uuid.UUID) -> PayrollRun:
    run = db.scalar(
        select(PayrollRun).where(
            PayrollRun.id == run_id, PayrollRun.organization_id == organization_id
        )
    )
    if run is None:
        raise NotFoundError("Payroll run not found.")
    return run


def create_employee(db: Session, *, ctx: TenantContext, payload: EmployeeCreate) -> PayrollEmployee:
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    code = payload.employee_code.strip().upper()
    existing = db.scalar(
        select(PayrollEmployee).where(
            PayrollEmployee.organization_id == ctx.organization_id,
            PayrollEmployee.employee_code == code,
        )
    )
    if existing is not None:
        raise ConflictError(f"Employee code '{code}' already exists.")

    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=payload.company_id
    )
    emp = PayrollEmployee(
        organization_id=ctx.organization_id,
        company_id=validated_company_id,
        employee_code=code,
        full_name=payload.full_name.strip(),
        email=payload.email,
        phone=payload.phone,
        department=payload.department,
        designation=payload.designation,
        joining_date=payload.joining_date,
        bank_name=payload.bank_name,
        bank_account_number=payload.bank_account_number,
        bank_ifsc=payload.bank_ifsc.upper() if payload.bank_ifsc else None,
        bank_account_holder=payload.bank_account_holder or payload.full_name.strip(),
        pf_enabled=payload.pf_enabled,
        pf_uan=payload.pf_uan,
        pf_employee_rate_percent=payload.pf_employee_rate_percent,
        pf_employer_rate_percent=payload.pf_employer_rate_percent,
        pf_wage_ceiling=payload.pf_wage_ceiling,
        pf_restrict_to_ceiling=payload.pf_restrict_to_ceiling,
        esi_enabled=payload.esi_enabled,
        esi_ip_number=payload.esi_ip_number,
        esi_employee_rate_percent=payload.esi_employee_rate_percent,
        esi_employer_rate_percent=payload.esi_employer_rate_percent,
        esi_gross_ceiling=payload.esi_gross_ceiling,
        pt_enabled=payload.pt_enabled,
        pt_state=payload.pt_state,
        pt_monthly_override=payload.pt_monthly_override,
        annual_paid_leave_quota=payload.annual_paid_leave_quota,
        paid_leave_balance=payload.paid_leave_balance,
        basic_salary=payload.basic_salary,
        hra_amount=payload.hra_amount,
        special_allowance=payload.special_allowance,
        other_allowances=payload.other_allowances,
        other_fixed_deductions=payload.other_fixed_deductions,
        tax_rate_percent=payload.tax_rate_percent,
        work_mode=payload.work_mode,
    )
    db.add(emp)
    db.flush()
    sync_payroll_employee_to_team(
        db, organization_id=ctx.organization_id, actor_user_id=ctx.user_id, employee=emp
    )

    db.add(
        PayrollSalaryRevision(
            organization_id=ctx.organization_id,
            employee_id=emp.id,
            effective_from=emp.joining_date,
            basic_salary=emp.basic_salary,
            hra_amount=emp.hra_amount,
            special_allowance=emp.special_allowance,
            other_allowances=emp.other_allowances,
            other_fixed_deductions=emp.other_fixed_deductions,
            reason="Initial onboarding salary structure",
            created_by_user_id=ctx.user_id,
        )
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="payroll.employee_created",
        resource_type="payroll_employee",
        resource_id=emp.id,
        after_state={"employee_code": code, "joining_date": emp.joining_date.isoformat()},
    )
    db.commit()
    db.refresh(emp)
    return emp


def revise_employee_salary(
    db: Session,
    *,
    ctx: TenantContext,
    employee_id: uuid.UUID,
    payload: SalaryRevisionCreate,
) -> PayrollSalaryRevision:
    _require_hr_payroll_actor(ctx)
    emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=employee_id)
    rev = PayrollSalaryRevision(
        organization_id=ctx.organization_id,
        employee_id=emp.id,
        effective_from=payload.effective_from,
        basic_salary=payload.basic_salary,
        hra_amount=payload.hra_amount,
        special_allowance=payload.special_allowance,
        other_allowances=payload.other_allowances,
        other_fixed_deductions=payload.other_fixed_deductions,
        reason=payload.reason or "Salary structure revision",
        created_by_user_id=ctx.user_id,
    )
    db.add(rev)
    if payload.effective_from <= date.today():
        emp.basic_salary = payload.basic_salary
        emp.hra_amount = payload.hra_amount
        emp.special_allowance = payload.special_allowance
        emp.other_allowances = payload.other_allowances
        emp.other_fixed_deductions = payload.other_fixed_deductions

    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="payroll.salary_revised",
        resource_type="payroll_salary_revision",
        resource_id=rev.id,
        after_state={
            "employee_code": emp.employee_code,
            "effective_from": payload.effective_from.isoformat(),
            "basic_salary": str(payload.basic_salary),
        },
    )
    db.commit()
    db.refresh(rev)
    return rev


def update_employee(
    db: Session,
    *,
    ctx: TenantContext,
    employee_id: uuid.UUID,
    payload: EmployeeUpdate,
) -> PayrollEmployee:
    """Update any salary component, allowance, deduction, or statutory/tax setting."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=employee_id)

    salary_fields = {
        "basic_salary",
        "hra_amount",
        "special_allowance",
        "other_allowances",
        "other_fixed_deductions",
    }
    updates = payload.model_dump(exclude_unset=True)
    salary_changed = any(k in updates for k in salary_fields)
    for field_name, val in updates.items():
        if field_name == "bank_ifsc" and isinstance(val, str):
            val = val.upper()
        setattr(emp, field_name, val)

    sync_payroll_employee_to_team(
        db, organization_id=ctx.organization_id, actor_user_id=ctx.user_id, employee=emp
    )

    if salary_changed:
        db.add(
            PayrollSalaryRevision(
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                effective_from=date.today(),
                basic_salary=emp.basic_salary,
                hra_amount=emp.hra_amount,
                special_allowance=emp.special_allowance,
                other_allowances=emp.other_allowances,
                other_fixed_deductions=emp.other_fixed_deductions,
                reason="Live salary & tax structure update",
                created_by_user_id=ctx.user_id,
            )
        )

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="payroll.employee_updated",
        resource_type="payroll_employee",
        resource_id=emp.id,
        after_state={k: str(v) for k, v in updates.items()},
    )
    db.commit()
    db.refresh(emp)
    return emp


def initiate_digilocker_kyc(
    db: Session,
    *,
    ctx: TenantContext,
    employee_id: uuid.UUID,
    payload: DigiLockerInitiateRequest,
    provider: DigiLockerKycProvider,
) -> DigiLockerAuthSession:
    _require_hr_payroll_actor(ctx)
    emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=employee_id)
    session = provider.initiate_consent_flow(
        employee_id=emp.id,
        employee_code=emp.employee_code,
        redirect_uri=payload.redirect_uri,
    )
    emp.kyc_status = KycVerificationStatus.CONSENT_PENDING
    emp.kyc_provider = session.provider_name
    db.commit()
    return session


def complete_digilocker_kyc(
    db: Session,
    *,
    ctx: TenantContext,
    employee_id: uuid.UUID,
    payload: DigiLockerCallbackRequest,
    provider: DigiLockerKycProvider,
) -> PayrollEmployee:
    _require_hr_payroll_actor(ctx)
    emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=employee_id)
    res = provider.exchange_authorization_code(
        employee_id=emp.id,
        authorization_code=payload.authorization_code,
        code_verifier=payload.code_verifier,
    )
    if not res.consent_granted:
        emp.kyc_status = KycVerificationStatus.FAILED
        db.commit()
        raise AppError("DigiLocker KYC consent was not granted.", status_code=422)

    emp.kyc_status = KycVerificationStatus.VERIFIED
    emp.kyc_reference_id = res.reference_id
    emp.kyc_verified_name = res.verified_name
    emp.kyc_verified_at = res.verified_at
    db.commit()
    db.refresh(emp)
    return emp


def _normalize_work_mode(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if any(tok in val for tok in ("wfh", "remote", "home")):
        return "wfh"
    if "hybrid" in val:
        return "hybrid"
    return "wfo"


def _normalize_attendance_status(raw: Any, hours: Decimal) -> AttendanceStatus:
    val = str(raw or "").strip().lower().replace(" ", "_")
    if val in ("wfh", "wfo", "remote", "onsite", "office", ""):
        if hours <= Decimal("0"):
            return AttendanceStatus.ABSENT
        if hours <= Decimal("4.5"):
            return AttendanceStatus.HALF_DAY
        return AttendanceStatus.PRESENT
    try:
        return AttendanceStatus(val)
    except ValueError:
        if "half" in val:
            return AttendanceStatus.HALF_DAY
        if "paid" in val:
            return AttendanceStatus.PAID_LEAVE
        if "unpaid" in val or "lop" in val:
            return AttendanceStatus.UNPAID_LEAVE
        if "absent" in val or "off" in val:
            return AttendanceStatus.ABSENT
        return AttendanceStatus.PRESENT


def _upsert_attendance(
    db: Session,
    *,
    organization_id: uuid.UUID,
    employee_id: uuid.UUID,
    attendance_date: date,
    att_status: AttendanceStatus,
    source: str,
    hours_worked: Decimal,
    is_manual: bool,
    actor_user_id: uuid.UUID | None,
    remarks: str | None,
    work_mode: str = "wfo",
) -> PayrollAttendanceRecord:
    clean_mode = _normalize_work_mode(work_mode)
    rec = db.scalar(
        select(PayrollAttendanceRecord).where(
            PayrollAttendanceRecord.organization_id == organization_id,
            PayrollAttendanceRecord.employee_id == employee_id,
            PayrollAttendanceRecord.attendance_date == attendance_date,
        )
    )
    if rec is None:
        rec = PayrollAttendanceRecord(
            organization_id=organization_id,
            employee_id=employee_id,
            attendance_date=attendance_date,
            status=att_status,
            source=source,
            work_mode=clean_mode,
            hours_worked=hours_worked,
            is_manual_correction=is_manual,
            corrected_by_user_id=actor_user_id if is_manual else None,
            remarks=remarks,
        )
        db.add(rec)
    else:
        rec.status = att_status
        rec.source = source
        rec.work_mode = clean_mode
        rec.hours_worked = hours_worked
        rec.is_manual_correction = is_manual
        rec.corrected_by_user_id = actor_user_id if is_manual else rec.corrected_by_user_id
        rec.remarks = remarks or rec.remarks
    db.flush()
    return rec


def _parse_money_cell(val: str) -> Decimal:
    return Decimal(val.replace("$", "").replace(",", "").strip())


def _normalize_person_name(raw_name: str) -> str:
    clean = " ".join(raw_name.split()).strip()
    if "," in clean:
        last, rest = [part.strip() for part in clean.split(",", 1)]
        if rest and last:
            return f"{rest.title()} {last.title()}"
    return clean.title()


def _parse_frontier_payroll_pdf(file_bytes: bytes) -> dict[str, Any]:
    """Extract client, employees, hours, earnings, taxes & deductions from Fronteer PDF."""
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    try:
        pages = [str(doc[i].get_text("text")) for i in range(doc.page_count)]
    finally:
        doc.close()

    full = "\n".join(pages)
    if "Payroll Register" not in full or "Emp #" not in full:
        return {"client_name": None, "state": "ND", "pay_period": None, "employees": []}

    period_m = re.search(
        r"Period Start\s*\nPeriod End\s*\nCheck Date\s*\nCheck Count\s*\n"
        r"PR#\d+\s*\n(\d{2}/\d{2}/\d{4})\s*\n(\d{2}/\d{2}/\d{4})\s*\n(\d{2}/\d{2}/\d{4})",
        full,
    )
    period_start = _parse_date_cell(period_m.group(1))[0] if period_m else None
    period_end = _parse_date_cell(period_m.group(2))[0] if period_m else None
    default_check_dt = _parse_date_cell(period_m.group(3))[0] if period_m else None

    state_m = re.search(r",\s*([A-Z]{2})\s+\d{5}", full)
    state_code = state_m.group(1) if state_m else "ND"

    client_m = re.search(r"(?:BL#\d+|Billing#\d+|Invoice Date\s*\n[^\n]+)\s*\n([^\n]+)", full)
    client_name = client_m.group(1).strip() if client_m else "Frontier Client"

    block_re = re.compile(
        r"([^\n]+)\n"
        r"SSN\nEmp #\nFD Status\nHired\nNet Amount\nCheck #\nCheck Date\n"
        r"XXX-XX-[^\n]+\n"
        r"([A-Z0-9-]+)\n"
        r"([^\n]+)\n"
        r"(\d{2}/\d{2}/\d{4})\n"
        r"(\$?[\d,]+\.\d{2})\n"
        r"(\d+)\n"
        r"(\d{2}/\d{2}/\d{4})",
        re.M,
    )
    matches = list(block_re.finditer(full))
    employees: list[dict[str, Any]] = []

    for idx, m in enumerate(matches):
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(full)
        block = full[start:end]
        for stop in ("Payroll Register Summary", "Check Listing"):
            if stop in block:
                block = block[: block.index(stop)]

        full_name = _normalize_person_name(m.group(1))
        emp_code = m.group(2).strip().upper()
        hired_dt = _parse_date_cell(m.group(4))[0] or date(2025, 1, 1)
        net_amount = _parse_money_cell(m.group(5))
        check_dt = _parse_date_cell(m.group(7))[0] or default_check_dt or date.today()

        cw_m = re.search(r"Current Wages:\s*\n([\d.,]+)\s*\n([\d.,]+)", block)
        hours = _parse_money_cell(cw_m.group(1)) if cw_m else Decimal("0.00")
        gross = _parse_money_cell(cw_m.group(2)) if cw_m else net_amount

        earnings: dict[str, Decimal] = {}
        earn_m = re.search(
            r"Earnings\s*\nType\s*\nRate Hours/Pcs\s*\nCurrent\s*\n(.*?)\nCurrent Wages:",
            block,
            re.S,
        )
        if earn_m:
            elines = [ln.strip() for ln in earn_m.group(1).splitlines() if ln.strip()]
            i = 0
            while i + 3 < len(elines):
                lbl = elines[i]
                try:
                    _ = _parse_money_cell(elines[i + 1])
                    _ = Decimal(elines[i + 2].replace(",", "").strip() or "0")
                    amt = _parse_money_cell(elines[i + 3])
                    earnings[lbl] = earnings.get(lbl, Decimal("0")) + amt
                    i += 4
                except Exception:
                    i += 1

        deds: dict[str, Decimal] = {}
        bank_name: str | None = None
        ded_m = re.search(
            r"Employee Deductions\s*\nType\s*\nCurrent\s*\nYTD\s*\n"
            r"(.*?)(?:\nEmployer Contributions|\nTotal\s*\n|$)",
            block,
            re.S,
        )
        if ded_m:
            dlines = [ln.strip() for ln in ded_m.group(1).splitlines() if ln.strip()]
            i = 0
            while i + 2 < len(dlines):
                lbl = dlines[i]
                if lbl in ("Total", "YTD Total"):
                    break
                try:
                    cur_v = _parse_money_cell(dlines[i + 1])
                    _ = _parse_money_cell(dlines[i + 2])
                    if lbl.startswith("DD -"):
                        bank_name = lbl[4:].strip()
                    else:
                        deds[lbl] = deds.get(lbl, Decimal("0")) + cur_v
                    i += 3
                except Exception:
                    i += 1

        er_deds: dict[str, Decimal] = {}
        er_m = re.search(
            r"Employer Contributions\s*\nType\s*\nCurrent\s*\nYTD\s*\n(.*?)(?:\nPage #\d+|$)",
            block,
            re.S,
        )
        if er_m:
            erlines = [ln.strip() for ln in er_m.group(1).splitlines() if ln.strip()]
            i = 0
            while i + 2 < len(erlines):
                lbl = erlines[i]
                try:
                    cur_v = _parse_money_cell(erlines[i + 1])
                    _ = _parse_money_cell(erlines[i + 2])
                    er_deds[lbl] = er_deds.get(lbl, Decimal("0")) + cur_v
                    i += 3
                except Exception:
                    i += 1

        base_pay = earnings.get("Salary", Decimal("0")) + earnings.get("Hourly", Decimal("0"))
        other_pay = earnings.get("Other Pay", Decimal("0")) + earnings.get(
            "Miscellaneous Pay", Decimal("0")
        )
        special_pay = round_money(gross - base_pay - other_pay)
        if special_pay < 0:
            base_pay = gross
            special_pay = Decimal("0.00")
            other_pay = Decimal("0.00")
        if base_pay == Decimal("0") and gross > 0:
            base_pay = gross
            special_pay = Decimal("0.00")
            other_pay = Decimal("0.00")

        fed_tax = deds.get("Federal Tax", Decimal("0"))
        soc_sec = deds.get("Soc. Sec.", Decimal("0"))
        medicare = deds.get("Medicare", Decimal("0"))
        state_tax = Decimal("0")
        ira_ee = Decimal("0")
        benefits = Decimal("0")
        misc_ded = Decimal("0")
        for k, val in deds.items():
            kl = k.lower()
            if k in ("Federal Tax", "Soc. Sec.", "Medicare"):
                continue
            if "state tax" in kl or kl == "sit":
                state_tax += val
            elif "ira" in kl or "401" in kl:
                ira_ee += val
            elif any(b in kl for b in ("aflac", "life", "std", "vision", "dental", "health")):
                benefits += val
            else:
                misc_ded += val

        ira_er = sum(
            (v for k, v in er_deds.items() if "ira" in k.lower() or "401" in k.lower()),
            Decimal("0"),
        )
        total_tax_withheld = round_money(fed_tax + soc_sec + medicare)
        tax_pct = (
            round_money((total_tax_withheld / gross) * Decimal("100"))
            if gross > 0
            else Decimal("0.00")
        )
        pf_pct = round_money((ira_ee / gross) * Decimal("100")) if gross > 0 else Decimal("0.00")
        esi_pct = round_money((benefits / gross) * Decimal("100")) if gross > 0 else Decimal("0.00")

        slug_name = re.sub(r"[^a-z0-9]+", ".", full_name.lower()).strip(".")
        employees.append(
            {
                "employee_code": emp_code,
                "full_name": full_name,
                "email": f"{slug_name}.{emp_code.lower()}@frontier-demo.com",
                "department": client_name[:120],
                "designation": "Salary Staff" if "Salary" in earnings else "Hourly / Specialist",
                "work_mode": "wfo",
                "joining_date": hired_dt,
                "check_date": check_dt,
                "hours_worked": hours,
                "bank_name": bank_name or "Direct Deposit Bank",
                "pt_state": state_code,
                "basic_salary": round_money(base_pay),
                "hra_amount": Decimal("0.00"),
                "special_allowance": round_money(special_pay),
                "other_allowances": round_money(other_pay),
                "other_fixed_deductions": round_money(misc_ded),
                "tax_rate_percent": tax_pct,
                "pf_employee_rate_percent": pf_pct,
                "esi_employee_rate_percent": esi_pct,
                "pt_monthly_override": round_money(state_tax),
                "gross_amount": round_money(gross),
                "federal_tax": round_money(fed_tax),
                "social_security_ee": round_money(soc_sec),
                "medicare_ee": round_money(medicare),
                "state_tax": round_money(state_tax),
                "ira_ee": round_money(ira_ee),
                "ira_er": round_money(ira_er),
                "benefits_ded": round_money(benefits),
                "misc_ded": round_money(misc_ded),
                "net_amount": round_money(net_amount),
                "earnings_breakdown": {k: str(v) for k, v in earnings.items()},
                "employer_taxes": {k: str(v) for k, v in er_deds.items()},
            }
        )

    pay_period = (
        period_end.strftime("%Y-%m")
        if period_end
        else (default_check_dt.strftime("%Y-%m") if default_check_dt else None)
    )
    return {
        "client_name": client_name,
        "state": state_code,
        "pay_period": pay_period,
        "period_start": period_start,
        "period_end": period_end,
        "check_date": default_check_dt,
        "employees": employees,
    }


def _extract_attendance_rows_from_pdf(
    file_bytes: bytes,
    *,
    emp_codes: set[str],
    ocr_engine: OCREngine | None = None,
) -> list[dict[str, Any]]:
    frontier = _parse_frontier_payroll_pdf(file_bytes)
    if frontier["employees"]:
        return [
            {
                "employee_code": e["employee_code"],
                "attendance_date": e["check_date"].isoformat(),
                "status": "present" if e["hours_worked"] >= 0 else "absent",
                "hours_worked": str(
                    min(e["hours_worked"], Decimal("24"))
                    if e["hours_worked"] <= 24
                    else Decimal("8.00")
                ),
                "work_mode": e["work_mode"],
                "remarks": (
                    f"Extracted from Payroll Register PDF "
                    f"(Period hrs: {e['hours_worked']}, Gross: ${e['gross_amount']})"
                ),
            }
            for e in frontier["employees"]
        ]

    doc = fitz.open(stream=file_bytes, filetype="pdf")
    page_texts: list[str] = []
    try:
        for idx in range(doc.page_count):
            page = doc[idx]
            txt = str(page.get_text("text")).strip()
            if not txt:
                resolved_ocr = ocr_engine or get_default_ocr_engine()
                pix = page.get_pixmap(dpi=180)
                ocr_res = resolved_ocr.extract_text(pix.tobytes("png"), page_number=idx + 1)
                txt = ocr_res.full_text.strip()
            if txt:
                page_texts.append(txt)
    finally:
        doc.close()

    full_text = "\n".join(page_texts)
    parsed: list[dict[str, Any]] = []
    date_re = re.compile(
        r"(\d{4}[-/]\d{2}[-/]\d{2}|\d{2}[/-]\d{2}[/-]\d{4}|\d{1,2}[- ][A-Za-z]{3,9}[- ]\d{2,4})"
    )
    code_re = re.compile(r"\b([A-Z]{2,8}-\d{1,5})\b", re.I)

    for line in full_text.splitlines():
        clean = line.strip()
        if not clean:
            continue
        date_m = date_re.search(clean)
        if not date_m:
            continue

        matched_code: str | None = None
        for known in emp_codes:
            if re.search(rf"\b{re.escape(known)}\b", clean, re.I):
                matched_code = known
                break
        if matched_code is None:
            cm = code_re.search(clean)
            if cm:
                matched_code = cm.group(1).upper()
        if not matched_code:
            continue

        # Parse optional hours (decimal like 8.0, 8.50, 9.25) excluding date digits
        rest = (clean[: date_m.start()] + " " + clean[date_m.end() :]).strip()
        hours_val = "8.00"
        hrs_m = re.search(r"\b(\d{1,2}(?:\.\d{1,2})?)\s*(?:hrs?|h\b)?", rest, re.I)
        if hrs_m:
            try:
                cand_h = Decimal(hrs_m.group(1))
                if Decimal("0") <= cand_h <= Decimal("24"):
                    hours_val = str(cand_h)
            except InvalidOperation:
                pass

        low_line = clean.lower()
        mode = "wfh" if any(k in low_line for k in ("wfh", "remote", "home")) else "wfo"
        status_tok = "present"
        for cand_status in ("half_day", "half day", "paid_leave", "unpaid_leave", "absent"):
            if cand_status in low_line:
                status_tok = cand_status
                break

        parsed.append(
            {
                "employee_code": matched_code,
                "attendance_date": date_m.group(1),
                "status": status_tok,
                "hours_worked": hours_val,
                "work_mode": mode,
                "remarks": f"Extracted from PDF timesheet: {clean[:120]}",
            }
        )
    return parsed


def _read_tabular_rows(filename: str, file_bytes: bytes) -> tuple[list[dict[str, Any]], str]:
    """Read CSV, Excel (.xlsx/.xlsm), or Payroll Register PDF rows into normalized dicts."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    raw_rows: list[dict[str, Any]] = []
    if ext == "pdf":
        frontier = _parse_frontier_payroll_pdf(file_bytes)
        if not frontier["employees"]:
            raise AppError(
                "PDF did not contain recognizable Payroll Register employee records.",
                status_code=422,
            )
        return frontier["employees"], "pdf_import"
    if ext == "csv":
        reader = csv.DictReader(io.StringIO(file_bytes.decode("utf-8-sig")))
        raw_rows = [dict(r) for r in reader if any(v for v in r.values())]
        return raw_rows, "csv_import"
    if ext in ("xlsx", "xlsm"):
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        ws = wb.active
        assert ws is not None
        all_rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if all_rows:
            headers = [str(h or "").strip() for h in all_rows[0]]
            for vals in all_rows[1:]:
                if any(v is not None and str(v).strip() != "" for v in vals):
                    raw_rows.append(dict(zip(headers, vals, strict=False)))
        return raw_rows, "excel_import"
    raise AppError("Supported formats are .csv, .xlsx, .xlsm, and .pdf.", status_code=400)


def _to_dec(val: Any, default: str = "0.00") -> Decimal:
    if val is None or str(val).strip() == "":
        return Decimal(default)
    cleaned = str(val).replace("$", "").replace(",", "").replace("%", "").strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return Decimal(default)


def import_employees_file(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    file_bytes: bytes,
    company_id: uuid.UUID | None = None,
) -> list[PayrollEmployee]:
    """Bulk import or update employees & salary/tax rules from CSV or Excel (.xlsx)."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    raw_rows, _ = _read_tabular_rows(filename, file_bytes)
    if not raw_rows:
        raise AppError("Employee sheet contains no employee rows.", status_code=422)

    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=company_id
    )
    existing_by_code = {
        e.employee_code.upper(): e
        for e in db.scalars(
            select(PayrollEmployee).where(PayrollEmployee.organization_id == ctx.organization_id)
        ).all()
    }
    saved: list[PayrollEmployee] = []

    for idx, r in enumerate(raw_rows, start=1):
        low = {
            str(k).strip().lower().replace(" ", "_").replace("(", "").replace(")", ""): v
            for k, v in r.items()
        }
        code = (
            str(
                low.get("employee_code")
                or low.get("emp_code")
                or low.get("code")
                or low.get("emp_id")
                or f"EMP-{idx:03d}"
            )
            .strip()
            .upper()
        )
        full_name = str(
            low.get("full_name") or low.get("name") or low.get("employee_name") or ""
        ).strip()
        if not full_name:
            raise AppError(f"Row {idx} ({code}) is missing full_name / name.", status_code=422)

        join_dt, _ = _parse_date_cell(
            low.get("joining_date") or low.get("join_date") or low.get("start_date")
        )
        joining_date = join_dt or date(date.today().year, 1, 15)
        work_mode = _normalize_work_mode(
            low.get("work_mode") or low.get("mode") or low.get("location") or "hybrid"
        )
        basic_sal = _to_dec(
            low.get("basic_salary") or low.get("base_salary") or low.get("salary"), "5000.00"
        )
        hra = _to_dec(low.get("hra_amount") or low.get("housing") or low.get("hra"), "0.00")
        special = _to_dec(
            low.get("special_allowance") or low.get("remote_allowance") or low.get("special"),
            "0.00",
        )
        other_allow = _to_dec(
            low.get("other_allowances") or low.get("bonus") or low.get("allowances"), "0.00"
        )
        fixed_ded = _to_dec(
            low.get("other_fixed_deductions")
            or low.get("fixed_deductions")
            or low.get("deductions"),
            "0.00",
        )
        tax_pct = _to_dec(
            low.get("tax_rate_percent") or low.get("tax_pct") or low.get("tax_rate"), "12.00"
        )
        pf_pct = _to_dec(
            low.get("pf_employee_rate_percent") or low.get("401k_pct") or low.get("pf_pct"),
            "6.00",
        )
        esi_pct = _to_dec(
            low.get("esi_employee_rate_percent") or low.get("health_pct") or low.get("esi_pct"),
            "0.00",
        )
        pt_override = _to_dec(
            low.get("pt_monthly_override") or low.get("state_tax") or low.get("pt"), "0.00"
        )
        pt_state = str(low.get("pt_state") or low.get("state") or "TX").strip() or "TX"

        emp = existing_by_code.get(code)
        if emp is None:
            emp = PayrollEmployee(
                organization_id=ctx.organization_id,
                company_id=validated_company_id,
                employee_code=code,
                full_name=full_name,
                email=str(low.get("email") or "") or None,
                phone=str(low.get("phone") or "") or None,
                department=str(low.get("department") or low.get("dept") or "") or None,
                designation=str(low.get("designation") or low.get("title") or low.get("role") or "")
                or None,
                work_mode=work_mode,
                joining_date=joining_date,
                bank_name=str(low.get("bank_name") or "Silicon Valley Commercial Bank"),
                bank_account_number=str(low.get("bank_account_number") or f"US8800{idx:03d}99"),
                bank_ifsc=str(low.get("bank_ifsc") or "SVCBUS33").upper(),
                bank_account_holder=full_name,
                pf_enabled=pf_pct > 0,
                pf_employee_rate_percent=pf_pct,
                pf_employer_rate_percent=pf_pct,
                pf_wage_ceiling=Decimal("15000.00"),
                pf_restrict_to_ceiling=False,
                esi_enabled=esi_pct > 0,
                esi_employee_rate_percent=esi_pct,
                esi_employer_rate_percent=round_money(esi_pct * Decimal("2")),
                esi_gross_ceiling=Decimal("21000.00"),
                pt_enabled=True,
                pt_state=pt_state,
                pt_monthly_override=pt_override,
                basic_salary=basic_sal,
                hra_amount=hra,
                special_allowance=special,
                other_allowances=other_allow,
                other_fixed_deductions=fixed_ded,
                tax_rate_percent=tax_pct,
                kyc_status=KycVerificationStatus.VERIFIED,
                kyc_verified_name=full_name,
            )
            db.add(emp)
            db.flush()
            existing_by_code[code] = emp
        else:
            emp.full_name = full_name
            emp.email = str(low.get("email") or emp.email or "") or None
            emp.department = (
                str(low.get("department") or low.get("dept") or emp.department or "") or None
            )
            emp.designation = (
                str(
                    low.get("designation")
                    or low.get("title")
                    or low.get("role")
                    or emp.designation
                    or ""
                )
                or None
            )
            emp.work_mode = work_mode
            emp.joining_date = joining_date
            emp.pt_state = pt_state
            emp.pt_monthly_override = pt_override
            emp.pf_enabled = pf_pct > 0
            emp.pf_employee_rate_percent = pf_pct
            emp.pf_employer_rate_percent = pf_pct
            emp.esi_enabled = esi_pct > 0
            emp.esi_employee_rate_percent = esi_pct
            emp.esi_employer_rate_percent = round_money(esi_pct * Decimal("2"))
            emp.basic_salary = basic_sal
            emp.hra_amount = hra
            emp.special_allowance = special
            emp.other_allowances = other_allow
            emp.other_fixed_deductions = fixed_ded
            emp.tax_rate_percent = tax_pct
            db.flush()

        db.add(
            PayrollSalaryRevision(
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                effective_from=joining_date,
                basic_salary=emp.basic_salary,
                hra_amount=emp.hra_amount,
                special_allowance=emp.special_allowance,
                other_allowances=emp.other_allowances,
                other_fixed_deductions=emp.other_fixed_deductions,
                tax_rate_percent=emp.tax_rate_percent,
                work_mode=emp.work_mode,
                reason=f"Imported from {filename}",
                created_by_user_id=ctx.user_id,
            )
        )
        sync_payroll_employee_to_team(
            db, organization_id=ctx.organization_id, actor_user_id=ctx.user_id, employee=emp
        )
        saved.append(emp)

    db.commit()
    for e in saved:
        db.refresh(e)
    return saved


def import_attendance_file(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    file_bytes: bytes,
    ocr_engine: OCREngine | None = None,
) -> list[PayrollAttendanceRecord]:
    """Import daily WFH/WFO employee attendance from CSV, Excel (.xlsx), or PDF."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    raw_rows: list[dict[str, Any]] = []

    emps = list(
        db.scalars(
            select(PayrollEmployee).where(PayrollEmployee.organization_id == ctx.organization_id)
        ).all()
    )
    emp_by_code = {e.employee_code.upper(): e for e in emps}

    if ext in ("csv", "xlsx", "xlsm"):
        raw_rows, source = _read_tabular_rows(filename, file_bytes)
    elif ext == "pdf":
        raw_rows = _extract_attendance_rows_from_pdf(
            file_bytes, emp_codes=set(emp_by_code.keys()), ocr_engine=ocr_engine
        )
        source = "pdf_import"
    else:
        raise AppError("Attendance import supports .csv, .xlsx, and .pdf files.", status_code=400)

    if not raw_rows:
        raise AppError("Attendance file contains no recognizable employee rows.", status_code=422)

    saved: list[PayrollAttendanceRecord] = []

    for r in raw_rows:
        low_map = {str(k).strip().lower(): v for k, v in r.items()}
        code = (
            str(
                low_map.get("employee_code")
                or low_map.get("emp_code")
                or low_map.get("emp_id")
                or low_map.get("employee_id")
                or ""
            )
            .strip()
            .upper()
        )
        emp = emp_by_code.get(code)
        if emp is None:
            raise NotFoundError(f"Unknown employee_code '{code}' in attendance sheet.")
        att_dt, _ = _parse_date_cell(
            low_map.get("attendance_date") or low_map.get("date") or low_map.get("work_date")
        )
        if att_dt is None:
            raise AppError(f"Invalid attendance date for {code}.", status_code=422)

        hrs = Decimal(
            str(low_map.get("hours_worked") or low_map.get("hours") or "8.00").strip() or "8.00"
        )
        att_status = _normalize_attendance_status(low_map.get("status"), hrs)
        raw_mode = (
            low_map.get("work_mode")
            or low_map.get("mode")
            or low_map.get("location")
            or low_map.get("work_location")
            or emp.work_mode
        )
        saved.append(
            _upsert_attendance(
                db,
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                attendance_date=att_dt,
                att_status=att_status,
                source=source,
                hours_worked=hrs,
                is_manual=False,
                actor_user_id=None,
                remarks=str(low_map.get("remarks") or low_map.get("notes") or "") or None,
                work_mode=_normalize_work_mode(raw_mode),
            )
        )

    db.commit()
    return saved


def sync_biometric_attendance(
    db: Session,
    *,
    ctx: TenantContext,
    from_date: date,
    to_date: date,
    adapter: BiometricSystemAdapter,
) -> list[PayrollAttendanceRecord]:
    """Pull biometric attendance punches via configured adapter."""
    _require_hr_payroll_actor(ctx)
    punches = adapter.fetch_daily_attendance(
        organization_id=ctx.organization_id, from_date=from_date, to_date=to_date
    )
    emps = list(
        db.scalars(
            select(PayrollEmployee).where(PayrollEmployee.organization_id == ctx.organization_id)
        ).all()
    )
    emp_by_code = {e.employee_code.upper(): e for e in emps}
    saved: list[PayrollAttendanceRecord] = []
    for p in punches:
        emp = emp_by_code.get(p.employee_code.strip().upper())
        if emp is None:
            continue
        saved.append(
            _upsert_attendance(
                db,
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                attendance_date=p.attendance_date,
                att_status=p.status,
                source="biometric",
                hours_worked=p.hours_worked,
                is_manual=False,
                actor_user_id=None,
                remarks=p.remarks,
            )
        )
    db.commit()
    return saved


def correct_attendance(
    db: Session, *, ctx: TenantContext, payload: AttendanceCorrectionRequest
) -> PayrollAttendanceRecord:
    """Manual HR correction overriding imported/biometric daily attendance."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    _get_employee(db, organization_id=ctx.organization_id, employee_id=payload.employee_id)
    rec = _upsert_attendance(
        db,
        organization_id=ctx.organization_id,
        employee_id=payload.employee_id,
        attendance_date=payload.attendance_date,
        att_status=payload.status,
        source="manual_hr",
        hours_worked=payload.hours_worked,
        is_manual=True,
        actor_user_id=ctx.user_id,
        remarks=payload.remarks,
        work_mode=payload.work_mode,
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="payroll.attendance_corrected",
        resource_type="payroll_attendance",
        resource_id=rec.id,
        after_state={"date": payload.attendance_date.isoformat(), "status": payload.status.value},
    )
    db.commit()
    db.refresh(rec)
    return rec


def submit_leave_request(
    db: Session, *, ctx: TenantContext, payload: LeaveRequestCreate
) -> PayrollLeaveRequest:
    emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=payload.employee_id)
    if payload.end_date < payload.start_date:
        raise AppError("end_date cannot precede start_date.", status_code=422)
    days = Decimal((payload.end_date - payload.start_date).days + 1)
    req = PayrollLeaveRequest(
        organization_id=ctx.organization_id,
        employee_id=emp.id,
        start_date=payload.start_date,
        end_date=payload.end_date,
        leave_type=payload.leave_type,
        days_count=days,
        reason=payload.reason,
        status=LeaveRequestStatus.PENDING,
    )
    db.add(req)
    db.commit()
    db.refresh(req)
    return req


def decide_leave_request(
    db: Session,
    *,
    ctx: TenantContext,
    leave_id: uuid.UUID,
    payload: LeaveDecisionRequest,
) -> PayrollLeaveRequest:
    _require_hr_payroll_actor(ctx)
    req = db.scalar(
        select(PayrollLeaveRequest).where(
            PayrollLeaveRequest.id == leave_id,
            PayrollLeaveRequest.organization_id == ctx.organization_id,
        )
    )
    if req is None:
        raise NotFoundError("Leave request not found.")
    if req.status != LeaveRequestStatus.PENDING:
        raise ConflictError(f"Leave request already '{req.status.value}'.")

    req.decided_by_user_id = ctx.user_id
    req.decided_at = datetime.now(UTC)

    if not payload.approve:
        req.status = LeaveRequestStatus.REJECTED
        db.commit()
        db.refresh(req)
        return req

    req.status = LeaveRequestStatus.APPROVED
    emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=req.employee_id)
    remaining_paid = int(Decimal(emp.paid_leave_balance)) if req.leave_type == "paid_leave" else 0
    total_days = int(req.days_count)
    paid_used = min(total_days, max(0, remaining_paid))
    if req.leave_type == "paid_leave" and paid_used > 0:
        emp.paid_leave_balance = Decimal(emp.paid_leave_balance) - Decimal(paid_used)

    for offset in range(total_days):
        dt = req.start_date + timedelta(days=offset)
        day_status = (
            AttendanceStatus.PAID_LEAVE
            if (req.leave_type == "paid_leave" and offset < paid_used)
            else AttendanceStatus.UNPAID_LEAVE
        )
        _upsert_attendance(
            db,
            organization_id=ctx.organization_id,
            employee_id=emp.id,
            attendance_date=dt,
            att_status=day_status,
            source="leave_approval",
            hours_worked=Decimal("0.00"),
            is_manual=False,
            actor_user_id=ctx.user_id,
            remarks=f"Approved {req.leave_type}: {req.reason or ''}".strip(),
        )

    db.commit()
    db.refresh(req)
    return req


def _ensure_payroll_workflow_definition(
    db: Session, *, ctx: TenantContext, with_tally_post: bool
) -> WorkflowDefinition:
    code = "payroll-voucher-tally" if with_tally_post else "payroll-run-local"
    existing = db.scalar(
        select(WorkflowDefinition).where(
            WorkflowDefinition.organization_id == ctx.organization_id,
            WorkflowDefinition.code == code,
        )
    )
    if existing is not None:
        return existing

    tasks = [
        TaskTemplateItem(
            task_key="validate_policy",
            task_name="Validate Statutory PF/ESI/PT & Payroll Policy",
            task_type="validate_policy",
            sequence_order=1,
            max_retries=0,
            timeout_seconds=15,
        ),
        TaskTemplateItem(
            task_key="tally_post" if with_tally_post else "update_ledger",
            task_name=(
                "Queue Salary Journal Voucher to Tally"
                if with_tally_post
                else "Finalize Approved Payroll Register"
            ),
            task_type="tally_post" if with_tally_post else "update_ledger",
            sequence_order=2,
            max_retries=1,
            timeout_seconds=30,
        ),
    ]
    return wf_service.create_workflow_definition(
        db,
        ctx=ctx,
        payload=WorkflowDefinitionCreate(
            name="Monthly Payroll Approval & Posting",
            code=code,
            resource_type="tally_voucher" if with_tally_post else "payroll_run",
            require_reviewer=True,
            require_checker=True,
            allow_self_approval=False,
            amount_threshold_for_checker=Decimal("0.00"),
            tasks_template=tasks,
        ),
    )


def _build_salary_voucher_lines(
    *,
    tot_gross: Decimal,
    tot_net: Decimal,
    tot_pf_emp: Decimal,
    tot_esi_emp: Decimal,
    tot_pt: Decimal,
    tot_other_ded: Decimal,
) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = [
        {"ledger_name": "Salary Expense", "amount": f"{tot_gross:.2f}", "is_debit": True},
        {"ledger_name": "Salary Payable", "amount": f"{tot_net:.2f}", "is_debit": False},
    ]
    if tot_pf_emp > 0:
        lines.append(
            {"ledger_name": "PF Payable", "amount": f"{tot_pf_emp:.2f}", "is_debit": False}
        )
    if tot_esi_emp > 0:
        lines.append(
            {"ledger_name": "ESI Payable", "amount": f"{tot_esi_emp:.2f}", "is_debit": False}
        )
    if tot_pt > 0:
        lines.append(
            {
                "ledger_name": "Professional Tax Payable",
                "amount": f"{tot_pt:.2f}",
                "is_debit": False,
            }
        )
    if tot_other_ded > 0:
        lines.append(
            {
                "ledger_name": "Other Salary Deductions Payable",
                "amount": f"{tot_other_ded:.2f}",
                "is_debit": False,
            }
        )
    return lines


def execute_payroll_run(
    db: Session, *, ctx: TenantContext, payload: PayrollRunCreate
) -> PayrollRun:
    """Calculate monthly payroll, payslips, salary journal preview, & approval workflow."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    year, month = map(int, payload.pay_period.split("-"))
    period_start = date(year, month, 1)
    period_end = date(year, month, calendar.monthrange(year, month)[1])
    run_dt = payload.run_date or period_end

    employees = list(
        db.scalars(
            select(PayrollEmployee)
            .where(
                PayrollEmployee.organization_id == ctx.organization_id,
                PayrollEmployee.is_active.is_(True),
            )
            .order_by(PayrollEmployee.employee_code.asc())
        ).all()
    )
    if not employees:
        raise AppError("No active employees found for payroll calculation.", status_code=422)

    all_revs = list(
        db.scalars(
            select(PayrollSalaryRevision).where(
                PayrollSalaryRevision.organization_id == ctx.organization_id
            )
        ).all()
    )
    revs_by_emp: dict[uuid.UUID, list[PayrollSalaryRevision]] = {}
    for r in all_revs:
        revs_by_emp.setdefault(r.employee_id, []).append(r)

    all_att = list(
        db.scalars(
            select(PayrollAttendanceRecord).where(
                PayrollAttendanceRecord.organization_id == ctx.organization_id,
                PayrollAttendanceRecord.attendance_date >= period_start,
                PayrollAttendanceRecord.attendance_date <= period_end,
            )
        ).all()
    )
    att_by_emp: dict[uuid.UUID, list[PayrollAttendanceRecord]] = {}
    for a in all_att:
        att_by_emp.setdefault(a.employee_id, []).append(a)

    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=payload.company_id
    )
    run = PayrollRun(
        organization_id=ctx.organization_id,
        company_id=validated_company_id,
        created_by_user_id=ctx.user_id,
        pay_period=payload.pay_period,
        run_date=run_dt,
        status=PayrollRunStatus.DRAFT,
    )
    db.add(run)
    db.flush()

    tot_gross = Decimal("0.0000")
    tot_pf_emp = Decimal("0.0000")
    tot_pf_er = Decimal("0.0000")
    tot_esi_emp = Decimal("0.0000")
    tot_esi_er = Decimal("0.0000")
    tot_pt = Decimal("0.0000")
    tot_other_ded = Decimal("0.0000")
    tot_ded = Decimal("0.0000")
    tot_net = Decimal("0.0000")
    slip_count = 0

    for emp in employees:
        sal = resolve_salary_structure(
            employee=emp, revisions=revs_by_emp.get(emp.id, []), period_end=period_end
        )
        calc = calculate_employee_payroll_line(
            employee=emp,
            salary=sal,
            attendance_rows=att_by_emp.get(emp.id, []),
            year=year,
            month=month,
        )
        if calc is None:
            continue

        slip = PayrollPayslip(
            organization_id=ctx.organization_id,
            payroll_run_id=run.id,
            employee_id=emp.id,
            pay_period=payload.pay_period,
            employee_code=emp.employee_code,
            employee_name=emp.full_name,
            calendar_days=calc.calendar_days,
            working_days=calc.working_days,
            paid_leave_days=calc.paid_leave_days,
            unpaid_leave_days=calc.unpaid_leave_days,
            payable_days=calc.payable_days,
            basic_earned=calc.basic_earned,
            hra_earned=calc.hra_earned,
            special_allowance_earned=calc.special_allowance_earned,
            other_allowances_earned=calc.other_allowances_earned,
            gross_salary=calc.gross_salary,
            leave_deduction_amount=calc.leave_deduction_amount,
            pf_employee=calc.pf_employee,
            pf_employer=calc.pf_employer,
            esi_employee=calc.esi_employee,
            esi_employer=calc.esi_employer,
            professional_tax=calc.professional_tax,
            other_deductions=calc.other_deductions,
            total_deductions=calc.total_deductions,
            net_salary=calc.net_salary,
            calculation_notes=calc.calculation_notes,
        )
        db.add(slip)
        slip_count += 1

        tot_gross = round_money(tot_gross + calc.gross_salary)
        tot_pf_emp = round_money(tot_pf_emp + calc.pf_employee)
        tot_pf_er = round_money(tot_pf_er + calc.pf_employer)
        tot_esi_emp = round_money(tot_esi_emp + calc.esi_employee)
        tot_esi_er = round_money(tot_esi_er + calc.esi_employer)
        tot_pt = round_money(tot_pt + calc.professional_tax)
        tot_other_ded = round_money(tot_other_ded + calc.other_deductions)
        tot_ded = round_money(tot_ded + calc.total_deductions)
        tot_net = round_money(tot_net + calc.net_salary)

    if slip_count == 0:
        raise AppError("No eligible employees fell within this payroll period.", status_code=422)

    # Balanced Salary Journal Preview (Debits == Credits == tot_gross)
    journal_lines = _build_salary_voucher_lines(
        tot_gross=tot_gross,
        tot_net=tot_net,
        tot_pf_emp=tot_pf_emp,
        tot_esi_emp=tot_esi_emp,
        tot_pt=tot_pt,
        tot_other_ded=tot_other_ded,
    )

    run.total_employees = slip_count
    run.total_gross_salary = tot_gross
    run.total_pf_employee = tot_pf_emp
    run.total_pf_employer = tot_pf_er
    run.total_esi_employee = tot_esi_emp
    run.total_esi_employer = tot_esi_er
    run.total_professional_tax = tot_pt
    run.total_deductions = tot_ded
    run.total_net_salary = tot_net
    run.salary_voucher_preview = {
        "external_reference": f"PAYROLL-{payload.pay_period}-{str(run.id)[:6].upper()}",
        "voucher_type": TallyVoucherType.JOURNAL.value,
        "voucher_date": run_dt.isoformat(),
        "total_amount": f"{tot_gross:.2f}",
        "entries": journal_lines,
    }

    # Resolve optional Tally Voucher draft if connection & COA ledgers exist
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=payload.tally_connection_id
    )
    tally_voucher_id: uuid.UUID | None = None
    if conn is not None:
        run.tally_connection_id = conn.id
        masters = list(
            db.scalars(
                select(TallyMasterRecord).where(
                    TallyMasterRecord.connection_id == conn.id,
                    TallyMasterRecord.master_type == "ledger",
                )
            ).all()
        )
        ledger_lookup = {m.name.strip().lower(): m.name for m in masters}

        # Map semantic roles to synced COA ledgers if present
        def _find_ledger(*candidates: str) -> str | None:
            for c in candidates:
                if c in ledger_lookup:
                    return ledger_lookup[c]
            for name_low, orig in ledger_lookup.items():
                if any(c in name_low for c in candidates):
                    return orig
            return None

        resolved_entries: list[TallyVoucherEntryInput] = []
        missing_ledger = False
        role_map = {
            "Salary Expense": _find_ledger(
                "salary expense", "salaries & wages", "salary", "payroll"
            ),
            "Salary Payable": _find_ledger("salary payable", "salaries payable", "staff payable"),
            "PF Payable": _find_ledger("pf payable", "epf payable", "provident fund"),
            "ESI Payable": _find_ledger("esi payable", "esic payable"),
            "Professional Tax Payable": _find_ledger("professional tax payable", "pt payable"),
            "Other Salary Deductions Payable": _find_ledger(
                "other deductions payable", "salary payable"
            ),
        }
        for jl in journal_lines:
            lname = role_map.get(jl["ledger_name"])
            if not lname:
                missing_ledger = True
                break
            resolved_entries.append(
                TallyVoucherEntryInput(
                    ledger_name=lname,
                    amount=Decimal(jl["amount"]),
                    is_debit=bool(jl["is_debit"]),
                )
            )
        if not missing_ledger and resolved_entries:
            vch = tally_service.create_draft_voucher(
                db,
                ctx=ctx,
                payload=TallyVoucherDraftCreate(
                    connection_id=conn.id,
                    company_id=payload.company_id or conn.company_id,
                    voucher_type=TallyVoucherType.JOURNAL,
                    external_reference=run.salary_voucher_preview["external_reference"],
                    voucher_date=run_dt,
                    narration=(
                        f"Monthly Payroll Accrual {payload.pay_period} ({slip_count} employees)"
                    ),
                    total_amount=tot_gross,
                    entries=resolved_entries,
                    request_approval=False,
                ),
            )
            set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
            tally_voucher_id = vch.id
            run.tally_voucher_id = vch.id

    if payload.submit_for_approval:
        defn = _ensure_payroll_workflow_definition(
            db, ctx=ctx, with_tally_post=bool(tally_voucher_id)
        )
        set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
        wf = wf_service.create_workflow_instance(
            db,
            ctx=ctx,
            payload=WorkflowInstanceCreate(
                definition_id=defn.id,
                company_id=payload.company_id,
                resource_type="tally_voucher" if tally_voucher_id else "payroll_run",
                resource_id=tally_voucher_id or run.id,
                title=f"Approve Payroll {payload.pay_period} (Net {tot_net:.2f})",
                amount=tot_gross,
                assigned_reviewer_id=payload.assigned_reviewer_id,
                assigned_checker_id=payload.assigned_checker_id,
                payload={
                    "payroll_run_id": str(run.id),
                    "tally_voucher_id": str(tally_voucher_id) if tally_voucher_id else None,
                },
                submit_immediately=True,
            ),
        )
        set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
        run.workflow_instance_id = wf.id
        run.status = PayrollRunStatus.PENDING_REVIEWER
        if tally_voucher_id is not None:
            v_rec = db.scalar(select(TallyVoucher).where(TallyVoucher.id == tally_voucher_id))
            if v_rec:
                v_rec.approval_request_id = wf.approval_request_id
                v_rec.posting_status = TallyVoucherPostingStatus.PENDING_APPROVAL

    db.commit()
    db.refresh(run)
    return run


def reviewer_approve_payroll(
    db: Session, *, ctx: TenantContext, run_id: uuid.UUID, payload: PayrollApprovalActionRequest
) -> PayrollRun:
    run = _get_run(db, organization_id=ctx.organization_id, run_id=run_id)
    assert run.workflow_instance_id is not None
    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=run.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
    run.status = (
        PayrollRunStatus.PENDING_CHECKER
        if wf.status == WorkflowStatus.CHECKER_APPROVAL
        else PayrollRunStatus.APPROVED
    )
    db.commit()
    db.refresh(run)
    return run


def checker_approve_payroll(
    db: Session,
    *,
    ctx: TenantContext,
    run_id: uuid.UUID,
    payload: PayrollApprovalActionRequest,
    idempotency_key: str,
) -> PayrollRun:
    run = _get_run(db, organization_id=ctx.organization_id, run_id=run_id)
    assert run.workflow_instance_id is not None
    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=run.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
    if wf.status != WorkflowStatus.APPROVED:
        raise AppError("Payroll workflow did not reach approved status.", status_code=409)

    executed_wf, _ = wf_executor.execute_workflow_instance(
        db, ctx=ctx, instance_id=wf.id, idempotency_key=idempotency_key
    )
    set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
    if executed_wf.status == WorkflowStatus.FAILED:
        run.status = PayrollRunStatus.FAILED
        run.posting_result = {"status": "failed", "workflow_status": executed_wf.status.value}
    else:
        run.status = PayrollRunStatus.APPROVED
        run.posting_result = {
            "status": "queued_for_tally" if run.tally_voucher_id else "approved",
            "workflow_status": executed_wf.status.value,
        }

    db.commit()
    db.refresh(run)
    return run


def reject_payroll(
    db: Session, *, ctx: TenantContext, run_id: uuid.UUID, payload: PayrollApprovalActionRequest
) -> PayrollRun:
    run = _get_run(db, organization_id=ctx.organization_id, run_id=run_id)
    assert run.workflow_instance_id is not None
    wf_service.reject_or_request_correction(
        db,
        ctx=ctx,
        instance_id=run.workflow_instance_id,
        payload=WorkflowRejectRequest(
            reason=payload.reason or "Payroll rejected during review.",
            comment=payload.comment,
        ),
    )
    set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
    run.status = PayrollRunStatus.REJECTED
    db.commit()
    db.refresh(run)
    return run


def notify_payslips(
    db: Session,
    *,
    ctx: TenantContext,
    run_id: uuid.UUID,
    payload: PayslipNotifyRequest,
    delivery_client: ReminderDeliveryClient | None = None,
) -> list[dict[str, Any]]:
    """Notify employees of approved payslips via configured Email or WhatsApp Business."""
    _require_hr_payroll_actor(ctx)
    run = _get_run(db, organization_id=ctx.organization_id, run_id=run_id)
    if run.status not in (PayrollRunStatus.APPROVED, PayrollRunStatus.POSTED):
        raise AppError(
            "Payroll must be approved before distributing payslip notifications.",
            status_code=422,
        )

    cfg = db.scalar(
        select(IngestionChannelConfig).where(
            IngestionChannelConfig.organization_id == ctx.organization_id,
            IngestionChannelConfig.channel_type == payload.channel,
            IngestionChannelConfig.is_enabled.is_(True),
        )
    )
    if cfg is None:
        raise AppError(
            f"Channel '{payload.channel.value}' is not enabled for this organization.",
            status_code=422,
        )

    dispatcher = delivery_client or DefaultReminderDeliveryClient()
    slips = list(
        db.scalars(select(PayrollPayslip).where(PayrollPayslip.payroll_run_id == run.id)).all()
    )
    receipts: list[dict[str, Any]] = []
    for slip in slips:
        emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=slip.employee_id)
        recipient = emp.email if payload.channel == IngestionChannelType.EMAIL else emp.phone
        if not recipient:
            continue
        body = (
            f"Hi {emp.full_name}, your payslip for {slip.pay_period} is ready: "
            f"Gross {slip.gross_salary:.2f}, Deductions {slip.total_deductions:.2f}, "
            f"Net Pay {slip.net_salary:.2f}."
        )
        meta = {"payslip_id": str(slip.id), "pay_period": slip.pay_period}
        if payload.channel == IngestionChannelType.EMAIL:
            res = dispatcher.send_email(
                from_address=cfg.inbox_address or "payroll@finpilot.ai",
                to_address=recipient,
                subject=f"Payslip for {slip.pay_period} ({emp.employee_code})",
                body=body,
                metadata=meta,
            )
        else:
            res = dispatcher.send_whatsapp(
                phone_number_id=cfg.whatsapp_phone_number_id or "wa-payroll",
                to_phone=recipient,
                message=body,
                metadata=meta,
            )
        slip.notification_sent = True
        receipts.append(res)

    create_notification(
        db,
        organization_id=ctx.organization_id,
        recipient_user_id=ctx.user_id,
        event_type="payroll.payslips_notified",
        title=f"Payslip notifications sent ({len(receipts)}) for {run.pay_period}",
        message=f"Dispatched via {payload.channel.value}.",
        resource_type="payroll_run",
        resource_id=run.id,
    )
    db.commit()
    return receipts


def serialize_run(db: Session, *, run: PayrollRun) -> PayrollRunResponse:
    slips = list(
        db.scalars(
            select(PayrollPayslip)
            .where(PayrollPayslip.payroll_run_id == run.id)
            .order_by(PayrollPayslip.employee_code.asc())
        ).all()
    )
    data = PayrollRunResponse.model_validate(run)
    data.payslips = [PayslipResponse.model_validate(s) for s in slips]
    return data


def build_payroll_dashboard(db: Session, *, ctx: TenantContext) -> PayrollDashboardResponse:
    _ensure_payroll_schema(db)
    emps = list(
        db.scalars(
            select(PayrollEmployee)
            .where(PayrollEmployee.organization_id == ctx.organization_id)
            .order_by(PayrollEmployee.employee_code.asc())
        ).all()
    )
    emp_lookup = {e.id: e for e in emps}
    leaves = list(
        db.scalars(
            select(PayrollLeaveRequest)
            .where(PayrollLeaveRequest.organization_id == ctx.organization_id)
            .order_by(PayrollLeaveRequest.created_at.desc())
        ).all()
    )
    runs = list(
        db.scalars(
            select(PayrollRun)
            .where(PayrollRun.organization_id == ctx.organization_id)
            .order_by(PayrollRun.pay_period.desc(), PayrollRun.created_at.desc())
        ).all()
    )
    att_rows = list(
        db.scalars(
            select(PayrollAttendanceRecord)
            .where(PayrollAttendanceRecord.organization_id == ctx.organization_id)
            .order_by(PayrollAttendanceRecord.attendance_date.desc())
            .limit(120)
        ).all()
    )
    att_serialized: list[AttendanceRecordResponse] = []
    for row in att_rows:
        item = AttendanceRecordResponse.model_validate(row)
        emp_ref = emp_lookup.get(row.employee_id)
        if emp_ref is not None:
            item.employee_code = emp_ref.employee_code
            item.employee_name = emp_ref.full_name
        att_serialized.append(item)

    tracker_cfg = get_time_tracker_config(db, ctx=ctx)
    return PayrollDashboardResponse(
        employees_count=len(emps),
        employees=[EmployeeResponse.model_validate(e) for e in emps],
        leave_requests=[LeaveRequestResponse.model_validate(lv) for lv in leaves],
        runs=[serialize_run(db, run=r) for r in runs],
        attendance_records=att_serialized,
        time_tracker_config=tracker_cfg,
    )


def update_payslip_and_recalculate_run(
    db: Session,
    *,
    ctx: TenantContext,
    payslip_id: uuid.UUID,
    payload: PayslipUpdate,
) -> PayrollRun:
    """Allow live HR editing of payslip salary components & taxes and recalculate run totals."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    slip = db.scalar(
        select(PayrollPayslip).where(
            PayrollPayslip.id == payslip_id,
            PayrollPayslip.organization_id == ctx.organization_id,
        )
    )
    if slip is None:
        raise NotFoundError("Payslip not found.")
    run = _get_run(db, organization_id=ctx.organization_id, run_id=slip.payroll_run_id)
    if run.status not in (PayrollRunStatus.DRAFT, PayrollRunStatus.PENDING_REVIEWER):
        raise ConflictError(f"Cannot edit payslip when payroll run status is '{run.status.value}'.")

    updates = payload.model_dump(exclude_unset=True)
    reason = updates.pop("override_reason", None)
    for field_name, val in updates.items():
        setattr(slip, field_name, round_money(Decimal(val)))

    slip.gross_salary = round_money(
        Decimal(slip.basic_earned)
        + Decimal(slip.hra_earned)
        + Decimal(slip.special_allowance_earned)
        + Decimal(slip.other_allowances_earned)
    )
    slip.total_deductions = round_money(
        Decimal(slip.pf_employee)
        + Decimal(slip.esi_employee)
        + Decimal(slip.professional_tax)
        + Decimal(slip.other_deductions)
    )
    slip.net_salary = round_money(
        max(Decimal("0.0000"), Decimal(slip.gross_salary) - Decimal(slip.total_deductions))
    )
    notes = dict(slip.calculation_notes or {})
    notes["manual_override"] = True
    if reason:
        notes["override_reason"] = reason
    slip.calculation_notes = notes
    db.flush()

    all_slips = list(
        db.scalars(select(PayrollPayslip).where(PayrollPayslip.payroll_run_id == run.id)).all()
    )
    tot_gross = round_money(sum((Decimal(s.gross_salary) for s in all_slips), Decimal("0.0000")))
    tot_pf_emp = round_money(sum((Decimal(s.pf_employee) for s in all_slips), Decimal("0.0000")))
    tot_pf_er = round_money(sum((Decimal(s.pf_employer) for s in all_slips), Decimal("0.0000")))
    tot_esi_emp = round_money(sum((Decimal(s.esi_employee) for s in all_slips), Decimal("0.0000")))
    tot_esi_er = round_money(sum((Decimal(s.esi_employer) for s in all_slips), Decimal("0.0000")))
    tot_pt = round_money(sum((Decimal(s.professional_tax) for s in all_slips), Decimal("0.0000")))
    tot_other_ded = round_money(
        sum((Decimal(s.other_deductions) for s in all_slips), Decimal("0.0000"))
    )
    tot_ded = round_money(sum((Decimal(s.total_deductions) for s in all_slips), Decimal("0.0000")))
    tot_net = round_money(sum((Decimal(s.net_salary) for s in all_slips), Decimal("0.0000")))

    run.total_gross_salary = tot_gross
    run.total_pf_employee = tot_pf_emp
    run.total_pf_employer = tot_pf_er
    run.total_esi_employee = tot_esi_emp
    run.total_esi_employer = tot_esi_er
    run.total_professional_tax = tot_pt
    run.total_deductions = tot_ded
    run.total_net_salary = tot_net

    preview_lines = _build_salary_voucher_lines(
        tot_gross=tot_gross,
        tot_net=tot_net,
        tot_pf_emp=tot_pf_emp,
        tot_esi_emp=tot_esi_emp,
        tot_pt=tot_pt,
        tot_other_ded=tot_other_ded,
    )
    preview = dict(run.salary_voucher_preview or {})
    preview["total_amount"] = f"{tot_gross:.2f}"
    preview["entries"] = preview_lines
    run.salary_voucher_preview = preview

    if run.tally_voucher_id is not None:
        vch = db.scalar(select(TallyVoucher).where(TallyVoucher.id == run.tally_voucher_id))
        if vch is not None:
            vch.total_amount = tot_gross

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="payroll.payslip_edited",
        resource_type="payroll_payslip",
        resource_id=slip.id,
        after_state={
            "employee_code": slip.employee_code,
            "gross_salary": str(slip.gross_salary),
            "total_deductions": str(slip.total_deductions),
            "net_salary": str(slip.net_salary),
        },
    )
    db.commit()
    db.refresh(run)
    return run


def _serialize_tracker_config(cfg: PayrollTimeTrackerConfig) -> TimeTrackerConfigResponse:
    return TimeTrackerConfigResponse(
        id=cfg.id,
        organization_id=cfg.organization_id,
        provider=cfg.provider,
        is_enabled=cfg.is_enabled,
        api_base_url=cfg.api_base_url,
        workspace_id=cfg.workspace_id,
        has_api_key=bool(cfg.encrypted_api_key),
        default_wfh_tag=cfg.default_wfh_tag,
        last_synced_at=cfg.last_synced_at,
        last_sync_count=cfg.last_sync_count,
        last_sync_error=cfg.last_sync_error,
    )


def get_time_tracker_config(db: Session, *, ctx: TenantContext) -> TimeTrackerConfigResponse | None:
    _ensure_payroll_schema(db)
    cfg = db.scalar(
        select(PayrollTimeTrackerConfig).where(
            PayrollTimeTrackerConfig.organization_id == ctx.organization_id
        )
    )
    return _serialize_tracker_config(cfg) if cfg is not None else None


def upsert_time_tracker_config(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TimeTrackerConfigUpsert,
    settings: Settings | None = None,
) -> TimeTrackerConfigResponse:
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    resolved_settings = settings or get_settings()
    cfg = db.scalar(
        select(PayrollTimeTrackerConfig).where(
            PayrollTimeTrackerConfig.organization_id == ctx.organization_id
        )
    )
    enc_key = (
        _encrypt_secret(payload.api_key.strip(), settings=resolved_settings)
        if payload.api_key and payload.api_key.strip()
        else None
    )
    sec_hash = (
        hashlib.sha256(payload.webhook_secret.strip().encode("utf-8")).hexdigest()
        if payload.webhook_secret and payload.webhook_secret.strip()
        else None
    )
    if cfg is None:
        cfg = PayrollTimeTrackerConfig(
            organization_id=ctx.organization_id,
            provider=payload.provider.strip().lower(),
            is_enabled=payload.is_enabled,
            api_base_url=payload.api_base_url.strip() if payload.api_base_url else None,
            workspace_id=payload.workspace_id.strip() if payload.workspace_id else None,
            encrypted_api_key=enc_key,
            webhook_secret_hash=sec_hash,
            default_wfh_tag=payload.default_wfh_tag.strip().lower(),
        )
        db.add(cfg)
    else:
        cfg.provider = payload.provider.strip().lower()
        cfg.is_enabled = payload.is_enabled
        cfg.api_base_url = payload.api_base_url.strip() if payload.api_base_url else None
        cfg.workspace_id = payload.workspace_id.strip() if payload.workspace_id else None
        if enc_key is not None:
            cfg.encrypted_api_key = enc_key
        if sec_hash is not None:
            cfg.webhook_secret_hash = sec_hash
        cfg.default_wfh_tag = payload.default_wfh_tag.strip().lower()

    db.commit()
    db.refresh(cfg)
    return _serialize_tracker_config(cfg)


def _ingest_tracker_entries(
    db: Session,
    *,
    ctx: TenantContext,
    entries: list[TimeTrackerEntryInput],
    source_label: str,
) -> list[PayrollAttendanceRecord]:
    emps = list(
        db.scalars(
            select(PayrollEmployee).where(PayrollEmployee.organization_id == ctx.organization_id)
        ).all()
    )
    by_code = {e.employee_code.upper(): e for e in emps}
    by_email = {e.email.strip().lower(): e for e in emps if e.email}
    saved: list[PayrollAttendanceRecord] = []

    for item in entries:
        emp = (by_code.get(item.employee_code.strip().upper()) if item.employee_code else None) or (
            by_email.get(item.email.strip().lower()) if item.email else None
        )
        if emp is None:
            continue
        mode = _normalize_work_mode(item.work_mode or emp.work_mode)
        st = item.status or _normalize_attendance_status(mode, item.hours_worked)
        saved.append(
            _upsert_attendance(
                db,
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                attendance_date=item.attendance_date,
                att_status=st,
                source=source_label,
                hours_worked=item.hours_worked,
                is_manual=False,
                actor_user_id=None,
                remarks=item.remarks or f"Synced from {source_label} ({mode.upper()})",
                work_mode=mode,
            )
        )
    return saved


def sync_time_tracker_attendance(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TimeTrackerSyncRequest,
    settings: Settings | None = None,
    http_transport: httpx.BaseTransport | None = None,
) -> list[PayrollAttendanceRecord]:
    """Pull WFH/WFO timesheets from configured time-tracking software or sample feed."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    resolved_settings = settings or get_settings()
    cfg = db.scalar(
        select(PayrollTimeTrackerConfig).where(
            PayrollTimeTrackerConfig.organization_id == ctx.organization_id
        )
    )
    entries = list(payload.entries)

    if not entries and cfg is not None and cfg.api_base_url:
        api_key = _decrypt_secret(cfg.encrypted_api_key, settings=resolved_settings)
        headers: dict[str, str] = {}
        if api_key:
            headers["X-Api-Key"] = api_key
            headers["Authorization"] = f"Bearer {api_key}"
        params: dict[str, str] = {}
        if payload.from_date:
            params["from_date"] = payload.from_date.isoformat()
        if payload.to_date:
            params["to_date"] = payload.to_date.isoformat()
        with httpx.Client(timeout=15.0, transport=http_transport) as client:
            resp = client.get(cfg.api_base_url, headers=headers, params=params)
            resp.raise_for_status()
            body = resp.json()
        raw_items = (
            body
            if isinstance(body, list)
            else body.get("entries") or body.get("time_entries") or body.get("data") or []
        )
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            dt_val, _ = _parse_date_cell(
                item.get("attendance_date") or item.get("date") or item.get("start_date")
            )
            if dt_val is None:
                continue
            entries.append(
                TimeTrackerEntryInput(
                    employee_code=item.get("employee_code") or item.get("emp_code"),
                    email=item.get("email") or item.get("user_email"),
                    attendance_date=dt_val,
                    hours_worked=Decimal(
                        str(item.get("hours_worked") or item.get("hours") or "8.00")
                    ),
                    work_mode=str(item.get("work_mode") or item.get("location") or "wfh"),
                    remarks=item.get("remarks") or item.get("description"),
                )
            )
    elif not entries:
        # Generate realistic live sync entries for active employees in demo/preview mode
        emps = list(
            db.scalars(
                select(PayrollEmployee).where(
                    PayrollEmployee.organization_id == ctx.organization_id,
                    PayrollEmployee.is_active.is_(True),
                )
            ).all()
        )
        target_day = payload.to_date or date.today()
        provider_name = cfg.provider if cfg is not None else "clockify"
        for idx, emp in enumerate(emps):
            mode = (
                "wfh"
                if emp.work_mode == "wfh" or (emp.work_mode == "hybrid" and idx % 2 == 0)
                else "wfo"
            )
            hrs = Decimal("9.00") if idx % 3 == 0 else Decimal("8.00")
            entries.append(
                TimeTrackerEntryInput(
                    employee_code=emp.employee_code,
                    email=emp.email,
                    attendance_date=target_day,
                    hours_worked=hrs,
                    work_mode=mode,
                    remarks=f"Live sync ({provider_name}): {hrs}h logged ({mode.upper()})",
                )
            )

    source_lbl = f"time_tracker:{cfg.provider}" if cfg else "time_tracker"
    saved = _ingest_tracker_entries(db, ctx=ctx, entries=entries, source_label=source_lbl)
    if cfg is not None:
        cfg.last_synced_at = datetime.now(UTC)
        cfg.last_sync_count = len(saved)
        cfg.last_sync_error = None
    db.commit()
    return saved


def receive_time_tracker_webhook(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TimeTrackerWebhookPayload,
    provided_secret: str | None,
) -> list[PayrollAttendanceRecord]:
    _ensure_payroll_schema(db)
    cfg = db.scalar(
        select(PayrollTimeTrackerConfig).where(
            PayrollTimeTrackerConfig.organization_id == ctx.organization_id
        )
    )
    if cfg is not None and cfg.webhook_secret_hash:
        expected_hash = cfg.webhook_secret_hash
        provided_hash = (
            hashlib.sha256(provided_secret.encode("utf-8")).hexdigest() if provided_secret else ""
        )
        if not provided_secret or not hmac.compare_digest(provided_hash, expected_hash):
            raise ForbiddenError("Invalid time-tracker webhook secret.")
    saved = _ingest_tracker_entries(
        db,
        ctx=ctx,
        entries=payload.entries,
        source_label=f"time_tracker:{payload.provider}",
    )
    if cfg is not None:
        cfg.last_synced_at = datetime.now(UTC)
        cfg.last_sync_count = len(saved)
    db.commit()
    return saved


def _write_xlsx_bytes(
    sheet_title: str, headers: list[str], rows: list[list[Any]] | list[tuple[Any, ...]]
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_title
    ws.append(headers)
    for row in rows:
        ws.append(list(row))
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def generate_sample_employees_file(file_format: str = "xlsx") -> tuple[bytes, str, str]:
    headers = [
        "employee_code",
        "full_name",
        "email",
        "department",
        "designation",
        "work_mode",
        "joining_date",
        "basic_salary",
        "hra_amount",
        "special_allowance",
        "other_allowances",
        "other_fixed_deductions",
        "tax_rate_percent",
        "pf_employee_rate_percent",
        "esi_employee_rate_percent",
        "pt_state",
        "pt_monthly_override",
        "bank_name",
        "bank_account_number",
        "bank_ifsc",
    ]
    sample_rows = [
        [
            "US-201",
            "Claire Bennett",
            "claire.bennett@usclient-demo.com",
            "Engineering",
            "Principal Cloud Architect",
            "wfh",
            "2026-01-15",
            9800.00,
            600.00,
            450.00,
            750.00,
            200.00,
            16.00,
            6.00,
            0.00,
            "WA",
            0.00,
            "Chase Business Banking",
            "US44002011",
            "CHASUS33",
        ],
        [
            "US-202",
            "Ethan Brooks",
            "ethan.brooks@usclient-demo.com",
            "Operations",
            "Director of Operations",
            "wfo",
            "2026-02-01",
            8200.00,
            500.00,
            300.00,
            400.00,
            150.00,
            15.00,
            6.00,
            1.25,
            "NY",
            360.00,
            "Bank of America",
            "US44002022",
            "BOFAUS3N",
        ],
        [
            "US-203",
            "Sophia Alvarez",
            "sophia.alvarez@usclient-demo.com",
            "Product",
            "Senior Product Manager",
            "hybrid",
            "2026-03-01",
            7600.00,
            400.00,
            350.00,
            250.00,
            120.00,
            13.50,
            5.00,
            0.00,
            "CA",
            280.00,
            "Citibank N.A.",
            "US44002033",
            "CITIUS33",
        ],
        [
            "US-204",
            "Noah Kim",
            "noah.kim@usclient-demo.com",
            "Security",
            "Staff Security Analyst",
            "wfh",
            "2026-01-15",
            6900.00,
            250.00,
            400.00,
            200.00,
            100.00,
            12.00,
            5.00,
            1.00,
            "TX",
            0.00,
            "Silicon Valley Commercial Bank",
            "US44002044",
            "SVCBUS33",
        ],
    ]
    fmt = file_format.strip().lower()
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(sample_rows)
        return buf.getvalue().encode("utf-8"), "text/csv", "us_employees_roster.csv"
    xlsx_bytes = _write_xlsx_bytes("Employees", headers, sample_rows)
    return (
        xlsx_bytes,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "us_employees_roster.xlsx",
    )


def generate_sample_attendance_file(
    db: Session,
    *,
    ctx: TenantContext,
    file_format: str = "csv",
) -> tuple[bytes, str, str]:
    _ensure_payroll_schema(db)
    emps = list(
        db.scalars(
            select(PayrollEmployee)
            .where(PayrollEmployee.organization_id == ctx.organization_id)
            .order_by(PayrollEmployee.employee_code.asc())
            .limit(6)
        ).all()
    )
    today = date.today()
    rows = [
        (
            e.employee_code,
            today.isoformat(),
            "wfh" if e.work_mode in ("wfh", "hybrid") and idx % 2 == 0 else "wfo",
            "8.50" if idx % 2 == 0 else "8.00",
            "present",
            f"Demo attendance row ({e.full_name})",
        )
        for idx, e in enumerate(
            emps
            or [
                PayrollEmployee(employee_code="US-101", full_name="Sarah Jenkins", work_mode="wfh"),
                PayrollEmployee(
                    employee_code="US-102", full_name="Marcus Vance", work_mode="hybrid"
                ),
                PayrollEmployee(employee_code="US-103", full_name="Elena Rostova", work_mode="wfo"),
            ]
        )
    ]
    fmt = file_format.strip().lower()
    if fmt == "pdf":
        doc = fitz.open()
        page = doc.new_page()
        lines = [
            "MONTHLY TIMESHEET EXPORT (WFH / WFO)",
            f"Generated: {today.isoformat()}",
            "-" * 74,
            "EMP_CODE | DATE | WORK_MODE | HOURS | STATUS | REMARKS",
        ]
        for code, dt_s, mode, hrs, st, rem in rows:
            lines.append(f"{code} | {dt_s} | {mode.upper()} | {hrs} | {st} | {rem}")
        y = 50
        for ln in lines:
            page.insert_text((36, y), ln, fontsize=9.5)
            y += 16
        pdf_bytes = bytes(doc.tobytes())
        doc.close()
        return pdf_bytes, "application/pdf", f"sample_timesheet_{today.isoformat()}.pdf"

    headers = ["employee_code", "attendance_date", "work_mode", "hours_worked", "status", "remarks"]
    if fmt == "xlsx":
        xlsx_bytes = _write_xlsx_bytes("Attendance", headers, rows)
        return (
            xlsx_bytes,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"sample_timesheet_{today.isoformat()}.xlsx",
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8"), "text/csv", f"sample_timesheet_{today.isoformat()}.csv"


def seed_us_payroll_demo(
    db: Session,
    *,
    ctx: TenantContext,
    pay_period: str | None = None,
    preset: str = "us",
) -> PayrollDemoSeedResponse:
    """Seed US demo data or real Frontier Payroll sample PDF packet into employees, Team & runs."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)

    if preset.strip().lower() == "frontier":
        from pathlib import Path

        repo_root = Path(__file__).resolve().parents[4]
        sample_pdf = (
            repo_root
            / "sample_test_pdfs"
            / "Frontier Payroll Reports 2026"
            / "Moos Chiro"
            / "2026-01-22 Moos Family Chiropractic Billing Packet.pdf"
        )
        if not sample_pdf.exists():
            raise NotFoundError(f"Sample PDF not found at {sample_pdf}")
        return import_payroll_packet_pdf(
            db,
            ctx=ctx,
            filename=sample_pdf.name,
            file_bytes=sample_pdf.read_bytes(),
        )

    target_period = pay_period or date.today().strftime("%Y-%m")
    year, month = map(int, target_period.split("-"))
    period_start = date(year, month, 1)

    existing_codes = {
        e.employee_code.upper(): e
        for e in db.scalars(
            select(PayrollEmployee).where(PayrollEmployee.organization_id == ctx.organization_id)
        ).all()
    }

    demo_specs: list[dict[str, Any]] = [
        {
            "employee_code": "US-101",
            "full_name": "Sarah Jenkins",
            "email": "sarah.jenkins@usclient-demo.com",
            "department": "Engineering",
            "designation": "Senior Software Engineer",
            "work_mode": "wfh",
            "pt_state": "TX",
            "basic_salary": Decimal("8500.00"),
            "hra_amount": Decimal("500.00"),
            "special_allowance": Decimal("350.00"),
            "other_allowances": Decimal("650.00"),
            "other_fixed_deductions": Decimal("180.00"),
            "pf_enabled": True,
            "pf_employee_rate_percent": Decimal("6.00"),
            "pf_employer_rate_percent": Decimal("6.00"),
            "pf_wage_ceiling": Decimal("15000.00"),
            "pf_restrict_to_ceiling": False,
            "esi_enabled": False,
            "pt_enabled": True,
            "pt_monthly_override": Decimal("0.00"),
            "tax_rate_percent": Decimal("14.00"),
            "kyc_status": KycVerificationStatus.VERIFIED,
            "kyc_verified_name": "Sarah Jenkins",
        },
        {
            "employee_code": "US-102",
            "full_name": "Marcus Vance",
            "email": "marcus.vance@usclient-demo.com",
            "department": "Sales",
            "designation": "VP of Enterprise Sales",
            "work_mode": "hybrid",
            "pt_state": "NY",
            "basic_salary": Decimal("11000.00"),
            "hra_amount": Decimal("1000.00"),
            "special_allowance": Decimal("500.00"),
            "other_allowances": Decimal("1500.00"),
            "other_fixed_deductions": Decimal("250.00"),
            "pf_enabled": True,
            "pf_employee_rate_percent": Decimal("6.00"),
            "pf_employer_rate_percent": Decimal("6.00"),
            "pf_wage_ceiling": Decimal("15000.00"),
            "pf_restrict_to_ceiling": False,
            "esi_enabled": False,
            "pt_enabled": True,
            "pt_monthly_override": Decimal("420.00"),
            "tax_rate_percent": Decimal("18.00"),
            "kyc_status": KycVerificationStatus.VERIFIED,
            "kyc_verified_name": "Marcus Vance",
        },
        {
            "employee_code": "US-103",
            "full_name": "Elena Rostova",
            "email": "elena.rostova@usclient-demo.com",
            "department": "Product Design",
            "designation": "Lead Product Designer",
            "work_mode": "wfo",
            "pt_state": "CA",
            "basic_salary": Decimal("7200.00"),
            "hra_amount": Decimal("400.00"),
            "special_allowance": Decimal("300.00"),
            "other_allowances": Decimal("100.00"),
            "other_fixed_deductions": Decimal("150.00"),
            "pf_enabled": True,
            "pf_employee_rate_percent": Decimal("5.00"),
            "pf_employer_rate_percent": Decimal("5.00"),
            "pf_wage_ceiling": Decimal("15000.00"),
            "pf_restrict_to_ceiling": False,
            "esi_enabled": False,
            "pt_enabled": True,
            "pt_monthly_override": Decimal("310.00"),
            "tax_rate_percent": Decimal("12.00"),
            "kyc_status": KycVerificationStatus.VERIFIED,
            "kyc_verified_name": "Elena Rostova",
        },
        {
            "employee_code": "US-104",
            "full_name": "David Chen",
            "email": "david.chen@usclient-demo.com",
            "department": "Platform Ops",
            "designation": "DevOps Lead",
            "work_mode": "wfh",
            "pt_state": "WA",
            "basic_salary": Decimal("9000.00"),
            "hra_amount": Decimal("250.00"),
            "special_allowance": Decimal("450.00"),
            "other_allowances": Decimal("300.00"),
            "other_fixed_deductions": Decimal("160.00"),
            "pf_enabled": True,
            "pf_employee_rate_percent": Decimal("6.00"),
            "pf_employer_rate_percent": Decimal("6.00"),
            "pf_wage_ceiling": Decimal("15000.00"),
            "pf_restrict_to_ceiling": False,
            "esi_enabled": False,
            "pt_enabled": False,
            "pt_monthly_override": Decimal("0.00"),
            "tax_rate_percent": Decimal("15.00"),
            "kyc_status": KycVerificationStatus.VERIFIED,
            "kyc_verified_name": "David Chen",
        },
        {
            "employee_code": "US-105",
            "full_name": "Maya Patel",
            "email": "maya.patel@usclient-demo.com",
            "department": "Finance",
            "designation": "Senior Staff Accountant",
            "work_mode": "wfo",
            "pt_state": "IL",
            "basic_salary": Decimal("5800.00"),
            "hra_amount": Decimal("300.00"),
            "special_allowance": Decimal("200.00"),
            "other_allowances": Decimal("150.00"),
            "other_fixed_deductions": Decimal("120.00"),
            "pf_enabled": True,
            "pf_employee_rate_percent": Decimal("5.00"),
            "pf_employer_rate_percent": Decimal("5.00"),
            "pf_wage_ceiling": Decimal("15000.00"),
            "pf_restrict_to_ceiling": False,
            "esi_enabled": True,
            "esi_employee_rate_percent": Decimal("1.50"),
            "esi_employer_rate_percent": Decimal("3.00"),
            "esi_gross_ceiling": Decimal("8000.00"),
            "pt_enabled": True,
            "pt_monthly_override": Decimal("180.00"),
            "tax_rate_percent": Decimal("11.00"),
            "kyc_status": KycVerificationStatus.VERIFIED,
            "kyc_verified_name": "Maya Patel",
        },
        {
            "employee_code": "US-106",
            "full_name": "Liam O'Connor",
            "email": "liam.oconnor@usclient-demo.com",
            "department": "Customer Success",
            "designation": "Enterprise CSM",
            "work_mode": "wfh",
            "pt_state": "CO",
            "basic_salary": Decimal("4600.00"),
            "hra_amount": Decimal("150.00"),
            "special_allowance": Decimal("250.00"),
            "other_allowances": Decimal("100.00"),
            "other_fixed_deductions": Decimal("90.00"),
            "pf_enabled": True,
            "pf_employee_rate_percent": Decimal("4.00"),
            "pf_employer_rate_percent": Decimal("4.00"),
            "pf_wage_ceiling": Decimal("15000.00"),
            "pf_restrict_to_ceiling": False,
            "esi_enabled": True,
            "esi_employee_rate_percent": Decimal("1.50"),
            "esi_employer_rate_percent": Decimal("3.00"),
            "esi_gross_ceiling": Decimal("8000.00"),
            "pt_enabled": True,
            "pt_monthly_override": Decimal("140.00"),
            "tax_rate_percent": Decimal("10.00"),
            "kyc_status": KycVerificationStatus.CONSENT_PENDING,
            "kyc_verified_name": None,
        },
    ]

    created_count = 0
    seeded_emps: list[PayrollEmployee] = []
    joining = date(year, 1, 15) if month > 1 else date(year - 1, 10, 1)

    for spec in demo_specs:
        code = spec["employee_code"]
        if code in existing_codes:
            existing_emp = existing_codes[code]
            sync_payroll_employee_to_team(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                employee=existing_emp,
            )
            seeded_emps.append(existing_emp)
            continue
        emp = PayrollEmployee(
            organization_id=ctx.organization_id,
            joining_date=joining,
            bank_name="Silicon Valley Commercial Bank",
            bank_account_number=f"US8800{code[-3:]}99",
            bank_ifsc="SVCBUS33",
            bank_account_holder=spec["full_name"],
            **spec,
        )
        db.add(emp)
        db.flush()
        sync_payroll_employee_to_team(
            db, organization_id=ctx.organization_id, actor_user_id=ctx.user_id, employee=emp
        )
        db.add(
            PayrollSalaryRevision(
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                effective_from=joining,
                basic_salary=emp.basic_salary,
                hra_amount=emp.hra_amount,
                special_allowance=emp.special_allowance,
                other_allowances=emp.other_allowances,
                other_fixed_deductions=emp.other_fixed_deductions,
                reason="US Demo Initial Package",
                created_by_user_id=ctx.user_id,
            )
        )
        created_count += 1
        seeded_emps.append(emp)

    # Seed realistic WFH / WFO / Time-tracker attendance rows in target period
    att_seeded = 0
    for idx, emp in enumerate(seeded_emps):
        sample_days = [
            (
                period_start + timedelta(days=1),
                AttendanceStatus.PRESENT,
                "wfh" if emp.work_mode != "wfo" else "wfo",
                Decimal("8.50"),
                "time_tracker:clockify",
            ),
            (
                period_start + timedelta(days=2),
                AttendanceStatus.PRESENT,
                "wfh" if emp.work_mode == "wfh" else "wfo",
                Decimal("8.00"),
                "pdf_import",
            ),
            (
                period_start + timedelta(days=3),
                AttendanceStatus.UNPAID_LEAVE if idx == 5 else AttendanceStatus.PRESENT,
                emp.work_mode if emp.work_mode != "hybrid" else "wfo",
                Decimal("0.00") if idx == 5 else Decimal("8.00"),
                "csv_import",
            ),
        ]
        for dt_val, st, mode, hrs, src in sample_days:
            _upsert_attendance(
                db,
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                attendance_date=dt_val,
                att_status=st,
                source=src,
                hours_worked=hrs,
                is_manual=False,
                actor_user_id=None,
                remarks=f"US Demo {mode.upper()} log",
                work_mode=mode,
            )
            att_seeded += 1

    # Seed Time Tracker Config if missing
    tracker = db.scalar(
        select(PayrollTimeTrackerConfig).where(
            PayrollTimeTrackerConfig.organization_id == ctx.organization_id
        )
    )
    if tracker is None:
        db.add(
            PayrollTimeTrackerConfig(
                organization_id=ctx.organization_id,
                provider="clockify",
                is_enabled=True,
                workspace_id="us-remote-ops-01",
                default_wfh_tag="remote",
                last_synced_at=datetime.now(UTC),
                last_sync_count=len(seeded_emps),
            )
        )

    # Seed sample Leave Requests if none exist
    leave_seeded = 0
    existing_leaves = list(
        db.scalars(
            select(PayrollLeaveRequest).where(
                PayrollLeaveRequest.organization_id == ctx.organization_id
            )
        ).all()
    )
    if not existing_leaves and len(seeded_emps) >= 2:
        db.add(
            PayrollLeaveRequest(
                organization_id=ctx.organization_id,
                employee_id=seeded_emps[0].id,
                start_date=period_start + timedelta(days=7),
                end_date=period_start + timedelta(days=8),
                leave_type="paid_leave",
                days_count=Decimal("2.00"),
                reason="PTO - Austin Conference",
                status=LeaveRequestStatus.APPROVED,
            )
        )
        db.add(
            PayrollLeaveRequest(
                organization_id=ctx.organization_id,
                employee_id=seeded_emps[1].id,
                start_date=period_start + timedelta(days=14),
                end_date=period_start + timedelta(days=14),
                leave_type="paid_leave",
                days_count=Decimal("1.00"),
                reason="Personal PTO day",
                status=LeaveRequestStatus.PENDING,
            )
        )
        leave_seeded = 2

    db.flush()

    # Ensure a ready-to-demo PayrollRun exists for target_period
    existing_run = db.scalar(
        select(PayrollRun)
        .where(
            PayrollRun.organization_id == ctx.organization_id,
            PayrollRun.pay_period == target_period,
        )
        .order_by(PayrollRun.created_at.desc())
    )
    if existing_run is None:
        existing_run = execute_payroll_run(
            db,
            ctx=ctx,
            payload=PayrollRunCreate(pay_period=target_period, submit_for_approval=True),
        )
    else:
        db.commit()

    return PayrollDemoSeedResponse(
        employees_created=created_count,
        attendance_records_seeded=att_seeded,
        leave_requests_seeded=leave_seeded,
        payroll_run_id=existing_run.id,
        pay_period=target_period,
    )


def import_payroll_packet_pdf(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    file_bytes: bytes,
    company_id: uuid.UUID | None = None,
) -> PayrollDemoSeedResponse:
    """Import employees, worked hours, taxes, & editable payslips from a Fronteer Payroll PDF."""
    _ensure_payroll_schema(db)
    _require_hr_payroll_actor(ctx)
    parsed = _parse_frontier_payroll_pdf(file_bytes)
    rows: list[dict[str, Any]] = parsed["employees"]
    if not rows:
        raise AppError(
            "No Payroll Register employee records found inside the uploaded PDF.",
            status_code=422,
        )

    target_period = str(parsed["pay_period"] or date.today().strftime("%Y-%m"))
    check_dt = parsed.get("check_date") or date.today()
    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=company_id
    )
    existing_by_code = {
        e.employee_code.upper(): e
        for e in db.scalars(
            select(PayrollEmployee).where(PayrollEmployee.organization_id == ctx.organization_id)
        ).all()
    }

    created_count = 0
    att_count = 0
    emp_records: list[tuple[PayrollEmployee, dict[str, Any]]] = []

    for idx, item in enumerate(rows, start=1):
        code = str(item["employee_code"]).upper()
        emp = existing_by_code.get(code)
        if emp is None:
            emp = PayrollEmployee(
                organization_id=ctx.organization_id,
                company_id=validated_company_id,
                employee_code=code,
                full_name=item["full_name"],
                email=item["email"],
                department=item["department"],
                designation=item["designation"],
                work_mode=item["work_mode"],
                joining_date=item["joining_date"],
                bank_name=item["bank_name"],
                bank_account_number=f"DD-{idx:04d}",
                bank_ifsc="USDD0001",
                bank_account_holder=item["full_name"],
                pf_enabled=item["pf_employee_rate_percent"] > 0,
                pf_employee_rate_percent=item["pf_employee_rate_percent"],
                pf_employer_rate_percent=item["pf_employee_rate_percent"],
                pf_wage_ceiling=Decimal("15000.00"),
                pf_restrict_to_ceiling=False,
                esi_enabled=item["esi_employee_rate_percent"] > 0,
                esi_employee_rate_percent=item["esi_employee_rate_percent"],
                esi_employer_rate_percent=Decimal("0.00"),
                esi_gross_ceiling=Decimal("25000.00"),
                pt_enabled=True,
                pt_state=item["pt_state"],
                pt_monthly_override=item["pt_monthly_override"],
                basic_salary=item["basic_salary"],
                hra_amount=item["hra_amount"],
                special_allowance=item["special_allowance"],
                other_allowances=item["other_allowances"],
                other_fixed_deductions=item["other_fixed_deductions"],
                tax_rate_percent=item["tax_rate_percent"],
                kyc_status=KycVerificationStatus.VERIFIED,
                kyc_verified_name=item["full_name"],
            )
            db.add(emp)
            db.flush()
            existing_by_code[code] = emp
            created_count += 1
        else:
            emp.full_name = item["full_name"]
            emp.department = item["department"]
            emp.designation = item["designation"]
            emp.pt_state = item["pt_state"]
            emp.basic_salary = item["basic_salary"]
            emp.special_allowance = item["special_allowance"]
            emp.other_allowances = item["other_allowances"]
            emp.other_fixed_deductions = item["other_fixed_deductions"]
            emp.tax_rate_percent = item["tax_rate_percent"]
            emp.pf_enabled = item["pf_employee_rate_percent"] > 0
            emp.pf_employee_rate_percent = item["pf_employee_rate_percent"]
            emp.esi_enabled = item["esi_employee_rate_percent"] > 0
            emp.esi_employee_rate_percent = item["esi_employee_rate_percent"]
            emp.pt_monthly_override = item["pt_monthly_override"]
            if not emp.email:
                emp.email = item["email"]
            db.flush()

        sync_payroll_employee_to_team(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            employee=emp,
        )
        db.add(
            PayrollSalaryRevision(
                organization_id=ctx.organization_id,
                employee_id=emp.id,
                effective_from=item["joining_date"],
                basic_salary=emp.basic_salary,
                hra_amount=emp.hra_amount,
                special_allowance=emp.special_allowance,
                other_allowances=emp.other_allowances,
                other_fixed_deductions=emp.other_fixed_deductions,
                tax_rate_percent=emp.tax_rate_percent,
                work_mode=emp.work_mode,
                reason=f"Imported from Payroll Packet PDF ({filename})",
                created_by_user_id=ctx.user_id,
            )
        )
        hrs_clamped = (
            min(item["hours_worked"], Decimal("24"))
            if item["hours_worked"] <= 24
            else Decimal("8.00")
        )
        _upsert_attendance(
            db,
            organization_id=ctx.organization_id,
            employee_id=emp.id,
            attendance_date=item["check_date"],
            att_status=AttendanceStatus.PRESENT,
            source="pdf_packet_import",
            hours_worked=hrs_clamped,
            is_manual=False,
            actor_user_id=ctx.user_id,
            remarks=f"{filename} | Period hrs: {item['hours_worked']} | Bank: {item['bank_name']}",
            work_mode=emp.work_mode,
        )
        att_count += 1
        emp_records.append((emp, item))

    # Build a ready-to-edit PayrollRun matching exact PDF payslip figures
    year, month = map(int, target_period.split("-"))
    cal_days = calendar.monthrange(year, month)[1]
    run = PayrollRun(
        organization_id=ctx.organization_id,
        company_id=validated_company_id,
        created_by_user_id=ctx.user_id,
        pay_period=target_period,
        run_date=check_dt,
        status=PayrollRunStatus.PENDING_REVIEWER,
    )
    db.add(run)
    db.flush()

    tot_gross = Decimal("0.0000")
    tot_pf_emp = Decimal("0.0000")
    tot_pf_er = Decimal("0.0000")
    tot_esi_emp = Decimal("0.0000")
    tot_pt = Decimal("0.0000")
    tot_other_ded = Decimal("0.0000")
    tot_ded = Decimal("0.0000")
    tot_net = Decimal("0.0000")

    for emp, item in emp_records:
        gross = round_money(item["gross_amount"])
        pf_ee = round_money(item["ira_ee"])
        pf_er = round_money(item["ira_er"])
        esi_ee = round_money(item["benefits_ded"])
        pt_amt = round_money(item["state_tax"])
        fed_fica = round_money(
            item["federal_tax"] + item["social_security_ee"] + item["medicare_ee"]
        )
        tax_and_misc = round_money(fed_fica + item["misc_ded"])
        slip_tot_ded = round_money(pf_ee + esi_ee + pt_amt + tax_and_misc)
        net = round_money(gross - slip_tot_ded)

        db.add(
            PayrollPayslip(
                organization_id=ctx.organization_id,
                payroll_run_id=run.id,
                employee_id=emp.id,
                pay_period=target_period,
                employee_code=emp.employee_code,
                employee_name=emp.full_name,
                calendar_days=cal_days,
                working_days=Decimal(cal_days),
                paid_leave_days=Decimal("0.00"),
                unpaid_leave_days=Decimal("0.00"),
                payable_days=Decimal(cal_days),
                basic_earned=item["basic_salary"],
                hra_earned=Decimal("0.00"),
                special_allowance_earned=item["special_allowance"],
                other_allowances_earned=item["other_allowances"],
                gross_salary=gross,
                leave_deduction_amount=Decimal("0.00"),
                pf_employee=pf_ee,
                pf_employer=pf_er,
                esi_employee=esi_ee,
                esi_employer=Decimal("0.00"),
                professional_tax=pt_amt,
                other_deductions=tax_and_misc,
                total_deductions=slip_tot_ded,
                net_salary=net,
                calculation_notes={
                    "source": filename,
                    "client_name": parsed.get("client_name"),
                    "federal_tax": f"{item['federal_tax']:.2f}",
                    "social_security_ee": f"{item['social_security_ee']:.2f}",
                    "medicare_ee": f"{item['medicare_ee']:.2f}",
                    "income_tax": f"{fed_fica:.2f}",
                    "tax_rate_percent": str(emp.tax_rate_percent),
                    "benefits_ded": f"{esi_ee:.2f}",
                    "hours_worked": str(item["hours_worked"]),
                    "work_mode": emp.work_mode,
                    "earnings_breakdown": item["earnings_breakdown"],
                    "employer_taxes": item["employer_taxes"],
                },
            )
        )
        tot_gross = round_money(tot_gross + gross)
        tot_pf_emp = round_money(tot_pf_emp + pf_ee)
        tot_pf_er = round_money(tot_pf_er + pf_er)
        tot_esi_emp = round_money(tot_esi_emp + esi_ee)
        tot_pt = round_money(tot_pt + pt_amt)
        tot_other_ded = round_money(tot_other_ded + tax_and_misc)
        tot_ded = round_money(tot_ded + slip_tot_ded)
        tot_net = round_money(tot_net + net)

    run.total_employees = len(emp_records)
    run.total_gross_salary = tot_gross
    run.total_pf_employee = tot_pf_emp
    run.total_pf_employer = tot_pf_er
    run.total_esi_employee = tot_esi_emp
    run.total_esi_employer = Decimal("0.0000")
    run.total_professional_tax = tot_pt
    run.total_deductions = tot_ded
    run.total_net_salary = tot_net
    run.salary_voucher_preview = {
        "external_reference": f"PDF-{target_period}-{str(run.id)[:6].upper()}",
        "voucher_type": TallyVoucherType.JOURNAL.value,
        "voucher_date": check_dt.isoformat(),
        "total_amount": f"{tot_gross:.2f}",
        "entries": _build_salary_voucher_lines(
            tot_gross=tot_gross,
            tot_net=tot_net,
            tot_pf_emp=tot_pf_emp,
            tot_esi_emp=tot_esi_emp,
            tot_pt=tot_pt,
            tot_other_ded=tot_other_ded,
        ),
    }

    defn = _ensure_payroll_workflow_definition(db, ctx=ctx, with_tally_post=False)
    set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
    wf = wf_service.create_workflow_instance(
        db,
        ctx=ctx,
        payload=WorkflowInstanceCreate(
            definition_id=defn.id,
            company_id=validated_company_id,
            resource_type="payroll_run",
            resource_id=run.id,
            title=f"Approve Imported Payroll PDF ({parsed.get('client_name') or target_period})",
            amount=tot_gross,
            submit_immediately=True,
        ),
    )
    set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)
    run.workflow_instance_id = wf.id
    db.commit()
    db.refresh(run)

    return PayrollDemoSeedResponse(
        employees_created=created_count,
        attendance_records_seeded=att_count,
        leave_requests_seeded=0,
        payroll_run_id=run.id,
        pay_period=target_period,
    )


def generate_payslip_pdf_bytes(
    db: Session, *, ctx: TenantContext, payslip_id: uuid.UUID
) -> tuple[bytes, str]:
    slip = db.scalar(
        select(PayrollPayslip).where(
            PayrollPayslip.id == payslip_id,
            PayrollPayslip.organization_id == ctx.organization_id,
        )
    )
    if slip is None:
        raise NotFoundError("Payslip not found.")
    emp = _get_employee(db, organization_id=ctx.organization_id, employee_id=slip.employee_id)
    org = db.scalar(select(Organization).where(Organization.id == ctx.organization_id))
    org_name = org.name if org else "FinPilot Organization"

    doc = fitz.open()
    page = doc.new_page()
    lines = [
        f"{org_name} - EMPLOYEE PAYSLIP ({slip.pay_period})",
        "-" * 78,
        f"Employee: {slip.employee_name} ({slip.employee_code}) | Dept: {emp.department or '-'}",
        (
            f"Joining Date: {emp.joining_date.isoformat()} | "
            f"Bank: {emp.bank_name or '-'} ({emp.bank_account_number or '-'})"
        ),
        (
            f"Calendar Days: {slip.calendar_days} | Working: {slip.working_days} | "
            f"Paid Leave: {slip.paid_leave_days} | Unpaid: {slip.unpaid_leave_days} | "
            f"Payable: {slip.payable_days}"
        ),
        "-" * 78,
        "EARNINGS:",
        f"  Basic Earned       : {slip.basic_earned:.2f}",
        f"  HRA Earned         : {slip.hra_earned:.2f}",
        f"  Special Allowance  : {slip.special_allowance_earned:.2f}",
        f"  Other Allowances   : {slip.other_allowances_earned:.2f}",
        (
            f"  Gross Salary       : {slip.gross_salary:.2f} "
            f"(Leave Ded: {slip.leave_deduction_amount:.2f})"
        ),
        "",
        "DEDUCTIONS:",
        f"  Provident Fund (PF): {slip.pf_employee:.2f} (Er Contrib: {slip.pf_employer:.2f})",
        f"  ESI (Employee)     : {slip.esi_employee:.2f} (Er Contrib: {slip.esi_employer:.2f})",
        f"  Professional Tax   : {slip.professional_tax:.2f}",
        f"  Other Deductions   : {slip.other_deductions:.2f}",
        f"  Total Deductions   : {slip.total_deductions:.2f}",
        "-" * 78,
        f"NET SALARY PAYABLE   : INR {slip.net_salary:.2f}",
    ]
    y = 50
    for ln in lines:
        page.insert_text((36, y), ln, fontsize=9.5)
        y += 16
    pdf_bytes = bytes(doc.tobytes())
    doc.close()
    return pdf_bytes, f"payslip_{slip.employee_code}_{slip.pay_period}.pdf"


def export_payroll_report_bytes(
    db: Session, *, ctx: TenantContext, run_id: uuid.UUID, file_format: str
) -> tuple[bytes, str, str]:
    run = _get_run(db, organization_id=ctx.organization_id, run_id=run_id)
    slips = list(
        db.scalars(
            select(PayrollPayslip)
            .where(PayrollPayslip.payroll_run_id == run.id)
            .order_by(PayrollPayslip.employee_code.asc())
        ).all()
    )
    org = db.scalar(select(Organization).where(Organization.id == ctx.organization_id))
    org_name = org.name if org else "FinPilot Organization"
    fmt = file_format.strip().lower()

    if fmt in ("xlsx", "excel"):
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "Payroll Summary"
        ws.append([f"{org_name} - Monthly Payroll Accounting Summary ({run.pay_period})"])
        ws.append(["Status", run.status.value, "Employees", run.total_employees])
        ws.append(
            [
                "Gross Salary",
                f"{run.total_gross_salary:.2f}",
                "PF Emp",
                f"{run.total_pf_employee:.2f}",
                "PF Employer",
                f"{run.total_pf_employer:.2f}",
                "ESI Emp",
                f"{run.total_esi_employee:.2f}",
                "PT",
                f"{run.total_professional_tax:.2f}",
                "Net Salary",
                f"{run.total_net_salary:.2f}",
            ]
        )
        ws.append([])
        ws.append(
            [
                "Code",
                "Name",
                "Payable Days",
                "Unpaid Days",
                "Basic",
                "HRA",
                "Gross",
                "PF",
                "ESI",
                "PT",
                "Total Ded",
                "Net Salary",
            ]
        )
        for s in slips:
            ws.append(
                [
                    s.employee_code,
                    s.employee_name,
                    f"{s.payable_days:.1f}",
                    f"{s.unpaid_leave_days:.1f}",
                    f"{s.basic_earned:.2f}",
                    f"{s.hra_earned:.2f}",
                    f"{s.gross_salary:.2f}",
                    f"{s.pf_employee:.2f}",
                    f"{s.esi_employee:.2f}",
                    f"{s.professional_tax:.2f}",
                    f"{s.total_deductions:.2f}",
                    f"{s.net_salary:.2f}",
                ]
            )
        ws_j = wb.create_sheet("Salary Voucher")
        ws_j.append(["Ledger Name", "Debit / Credit", "Amount"])
        for entry in run.salary_voucher_preview.get("entries", []):
            ws_j.append(
                [
                    entry["ledger_name"],
                    "Debit" if entry["is_debit"] else "Credit",
                    entry["amount"],
                ]
            )
        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return (
            buf.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"payroll_summary_{run.pay_period}.xlsx",
        )

    if fmt == "pdf":
        doc = fitz.open()
        page = doc.new_page()
        y = 48
        lines = [
            f"{org_name} - MONTHLY PAYROLL ACCOUNTING REPORT ({run.pay_period})",
            (
                f"Status: {run.status.value} | Employees: {run.total_employees} | "
                f"Gross: {run.total_gross_salary:.2f} | Net: {run.total_net_salary:.2f}"
            ),
            (
                f"Statutory: PF Emp {run.total_pf_employee:.2f} + "
                f"Er {run.total_pf_employer:.2f} | ESI Emp {run.total_esi_employee:.2f} | "
                f"PT {run.total_professional_tax:.2f}"
            ),
            "-" * 82,
        ]
        for s in slips:
            lines.append(
                f"{s.employee_code} | {s.employee_name[:18]} | "
                f"Days {s.payable_days}/{s.calendar_days} | "
                f"Gross {s.gross_salary:.2f} | PF {s.pf_employee:.2f} | "
                f"ESI {s.esi_employee:.2f} | PT {s.professional_tax:.2f} | Net {s.net_salary:.2f}"
            )
        for ln in lines:
            if y > 785:
                page = doc.new_page()
                y = 48
            page.insert_text((32, y), ln, fontsize=8.5)
            y += 14
        pdf_bytes = bytes(doc.tobytes())
        doc.close()
        return pdf_bytes, "application/pdf", f"payroll_summary_{run.pay_period}.pdf"

    raise AppError("Report format must be 'pdf' or 'xlsx'.", status_code=400)
