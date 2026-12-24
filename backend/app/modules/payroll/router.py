"""FastAPI router for employee payroll, attendance, leaves, KYC, approvals, & payslips."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, File, Header, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.security import Permission, TenantContext, require_permission
from app.modules.payroll import service as payroll_service
from app.modules.payroll.adapters import (
    BiometricSystemAdapter,
    DigiLockerKycProvider,
    UnconfiguredBiometricAdapter,
    UnconfiguredDigiLockerKycProvider,
)
from app.modules.payroll.models import PayrollAttendanceRecord, PayrollEmployee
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
    PayslipUpdate,
    SalaryRevisionCreate,
    TimeTrackerConfigResponse,
    TimeTrackerConfigUpsert,
    TimeTrackerSyncRequest,
    TimeTrackerWebhookPayload,
)
from app.modules.reporting.aging_service import (
    DefaultReminderDeliveryClient,
    ReminderDeliveryClient,
)

router = APIRouter(prefix="/payroll", tags=["payroll"])


def get_biometric_adapter() -> BiometricSystemAdapter:
    return UnconfiguredBiometricAdapter()


def get_digilocker_provider() -> DigiLockerKycProvider:
    return UnconfiguredDigiLockerKycProvider()


def get_payroll_delivery_client() -> ReminderDeliveryClient:
    return DefaultReminderDeliveryClient()


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "payroll",
        "status": "active",
        "description": (
            "Employee payroll, attendance/leaves, KYC abstraction, & Tally salary posting."
        ),
    }


@router.get("/dashboard", response_model=PayrollDashboardResponse)
def get_payroll_dashboard(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollDashboardResponse:
    return payroll_service.build_payroll_dashboard(db, ctx=ctx)


@router.post("/employees", response_model=EmployeeResponse, status_code=status.HTTP_201_CREATED)
def create_employee(
    payload: EmployeeCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> EmployeeResponse:
    emp = payroll_service.create_employee(db, ctx=ctx, payload=payload)
    return EmployeeResponse.model_validate(emp)


@router.patch("/employees/{employee_id}", response_model=EmployeeResponse)
def update_employee(
    employee_id: uuid.UUID,
    payload: EmployeeUpdate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> EmployeeResponse:
    emp = payroll_service.update_employee(db, ctx=ctx, employee_id=employee_id, payload=payload)
    return EmployeeResponse.model_validate(emp)


@router.post("/demo-seed", response_model=PayrollDemoSeedResponse)
def seed_us_payroll_demo(
    pay_period: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    preset: str = Query(default="us", pattern="^(us|frontier)$"),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollDemoSeedResponse:
    return payroll_service.seed_us_payroll_demo(db, ctx=ctx, pay_period=pay_period, preset=preset)


@router.post(
    "/import-packet-pdf",
    response_model=PayrollDemoSeedResponse,
    status_code=status.HTTP_201_CREATED,
)
def import_payroll_packet_pdf(
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollDemoSeedResponse:
    return payroll_service.import_payroll_packet_pdf(
        db,
        ctx=ctx,
        filename=file.filename or "payroll_packet.pdf",
        file_bytes=file.file.read(),
    )


@router.post(
    "/employees/import", response_model=list[EmployeeResponse], status_code=status.HTTP_201_CREATED
)
def import_employees_sheet(
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[EmployeeResponse]:
    rows = payroll_service.import_employees_file(
        db,
        ctx=ctx,
        filename=file.filename or "employees.xlsx",
        file_bytes=file.file.read(),
    )
    return [EmployeeResponse.model_validate(e) for e in rows]


@router.get("/employees/sample")
def download_sample_employees(
    format: str = Query(default="xlsx", pattern="^(csv|xlsx)$"),  # noqa: A002
    _ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
) -> Response:
    content, media_type, fname = payroll_service.generate_sample_employees_file(file_format=format)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/employees", response_model=list[EmployeeResponse])
def list_employees(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[EmployeeResponse]:
    rows = db.scalars(
        select(PayrollEmployee)
        .where(PayrollEmployee.organization_id == ctx.organization_id)
        .order_by(PayrollEmployee.employee_code.asc())
    ).all()
    return [EmployeeResponse.model_validate(e) for e in rows]


@router.post("/employees/{employee_id}/salary-revision", status_code=status.HTTP_201_CREATED)
def create_salary_revision(
    employee_id: uuid.UUID,
    payload: SalaryRevisionCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    rev = payroll_service.revise_employee_salary(
        db, ctx=ctx, employee_id=employee_id, payload=payload
    )
    return {
        "id": str(rev.id),
        "employee_id": str(rev.employee_id),
        "effective_from": rev.effective_from.isoformat(),
        "basic_salary": str(rev.basic_salary),
    }


@router.post("/employees/{employee_id}/kyc/digilocker/initiate")
def initiate_digilocker_kyc(
    employee_id: uuid.UUID,
    payload: DigiLockerInitiateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    provider: DigiLockerKycProvider = Depends(get_digilocker_provider),
) -> dict[str, str]:
    sess = payroll_service.initiate_digilocker_kyc(
        db, ctx=ctx, employee_id=employee_id, payload=payload, provider=provider
    )
    return {
        "authorization_url": sess.authorization_url,
        "state_token": sess.state_token,
        "provider_name": sess.provider_name,
    }


@router.post("/employees/{employee_id}/kyc/digilocker/callback", response_model=EmployeeResponse)
def complete_digilocker_kyc(
    employee_id: uuid.UUID,
    payload: DigiLockerCallbackRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    provider: DigiLockerKycProvider = Depends(get_digilocker_provider),
) -> EmployeeResponse:
    emp = payroll_service.complete_digilocker_kyc(
        db, ctx=ctx, employee_id=employee_id, payload=payload, provider=provider
    )
    return EmployeeResponse.model_validate(emp)


@router.post(
    "/attendance/import",
    response_model=list[AttendanceRecordResponse],
    status_code=status.HTTP_201_CREATED,
)
def import_attendance_sheet(
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[AttendanceRecordResponse]:
    rows = payroll_service.import_attendance_file(
        db,
        ctx=ctx,
        filename=file.filename or "attendance.csv",
        file_bytes=file.file.read(),
    )
    return [AttendanceRecordResponse.model_validate(r) for r in rows]


@router.get("/attendance/sample")
def download_sample_attendance(
    format: str = Query(default="xlsx", pattern="^(csv|xlsx|pdf)$"),  # noqa: A002
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> Response:
    content, media_type, fname = payroll_service.generate_sample_attendance_file(
        db, ctx=ctx, file_format=format
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/time-tracker/config", response_model=TimeTrackerConfigResponse | None)
def get_time_tracker_config(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TimeTrackerConfigResponse | None:
    return payroll_service.get_time_tracker_config(db, ctx=ctx)


@router.put("/time-tracker/config", response_model=TimeTrackerConfigResponse)
def upsert_time_tracker_config(
    payload: TimeTrackerConfigUpsert,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TimeTrackerConfigResponse:
    return payroll_service.upsert_time_tracker_config(
        db, ctx=ctx, payload=payload, settings=settings
    )


@router.post("/time-tracker/sync", response_model=list[AttendanceRecordResponse])
def sync_time_tracker(
    payload: TimeTrackerSyncRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[AttendanceRecordResponse]:
    rows = payroll_service.sync_time_tracker_attendance(
        db, ctx=ctx, payload=payload, settings=settings
    )
    return [AttendanceRecordResponse.model_validate(r) for r in rows]


@router.post("/time-tracker/webhook", response_model=list[AttendanceRecordResponse])
def ingest_time_tracker_webhook(
    payload: TimeTrackerWebhookPayload,
    x_timetracker_secret: str | None = Header(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[AttendanceRecordResponse]:
    rows = payroll_service.receive_time_tracker_webhook(
        db, ctx=ctx, payload=payload, provided_secret=x_timetracker_secret
    )
    return [AttendanceRecordResponse.model_validate(r) for r in rows]


@router.post("/attendance/biometric/sync", response_model=list[AttendanceRecordResponse])
def sync_biometric_attendance(
    from_date: date,
    to_date: date,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    adapter: BiometricSystemAdapter = Depends(get_biometric_adapter),
) -> list[AttendanceRecordResponse]:
    rows = payroll_service.sync_biometric_attendance(
        db, ctx=ctx, from_date=from_date, to_date=to_date, adapter=adapter
    )
    return [AttendanceRecordResponse.model_validate(r) for r in rows]


@router.post("/attendance/correct", response_model=AttendanceRecordResponse)
def correct_attendance(
    payload: AttendanceCorrectionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> AttendanceRecordResponse:
    rec = payroll_service.correct_attendance(db, ctx=ctx, payload=payload)
    return AttendanceRecordResponse.model_validate(rec)


@router.get("/attendance", response_model=list[AttendanceRecordResponse])
def list_attendance(
    employee_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[AttendanceRecordResponse]:
    stmt = select(PayrollAttendanceRecord).where(
        PayrollAttendanceRecord.organization_id == ctx.organization_id
    )
    if employee_id:
        stmt = stmt.where(PayrollAttendanceRecord.employee_id == employee_id)
    rows = db.scalars(stmt.order_by(PayrollAttendanceRecord.attendance_date.desc())).all()
    return [AttendanceRecordResponse.model_validate(r) for r in rows]


@router.post("/leaves", response_model=LeaveRequestResponse, status_code=status.HTTP_201_CREATED)
def submit_leave_request(
    payload: LeaveRequestCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> LeaveRequestResponse:
    req = payroll_service.submit_leave_request(db, ctx=ctx, payload=payload)
    return LeaveRequestResponse.model_validate(req)


@router.post("/leaves/{leave_id}/decision", response_model=LeaveRequestResponse)
def decide_leave_request(
    leave_id: uuid.UUID,
    payload: LeaveDecisionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> LeaveRequestResponse:
    req = payroll_service.decide_leave_request(db, ctx=ctx, leave_id=leave_id, payload=payload)
    return LeaveRequestResponse.model_validate(req)


@router.post("/runs", response_model=PayrollRunResponse, status_code=status.HTTP_201_CREATED)
def run_monthly_payroll(
    payload: PayrollRunCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollRunResponse:
    run = payroll_service.execute_payroll_run(db, ctx=ctx, payload=payload)
    return payroll_service.serialize_run(db, run=run)


@router.post("/runs/{run_id}/reviewer-approve", response_model=PayrollRunResponse)
def reviewer_approve_payroll(
    run_id: uuid.UUID,
    payload: PayrollApprovalActionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollRunResponse:
    run = payroll_service.reviewer_approve_payroll(db, ctx=ctx, run_id=run_id, payload=payload)
    return payroll_service.serialize_run(db, run=run)


@router.post("/runs/{run_id}/checker-approve", response_model=PayrollRunResponse)
def checker_approve_payroll(
    run_id: uuid.UUID,
    payload: PayrollApprovalActionRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollRunResponse:
    if not idempotency_key or len(idempotency_key.strip()) < 4:
        raise AppError("Idempotency-Key header is required.", status_code=400)
    run = payroll_service.checker_approve_payroll(
        db, ctx=ctx, run_id=run_id, payload=payload, idempotency_key=idempotency_key.strip()
    )
    return payroll_service.serialize_run(db, run=run)


@router.post("/runs/{run_id}/reject", response_model=PayrollRunResponse)
def reject_payroll(
    run_id: uuid.UUID,
    payload: PayrollApprovalActionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollRunResponse:
    run = payroll_service.reject_payroll(db, ctx=ctx, run_id=run_id, payload=payload)
    return payroll_service.serialize_run(db, run=run)


@router.post("/runs/{run_id}/notify-payslips")
def notify_payslips(
    run_id: uuid.UUID,
    payload: PayslipNotifyRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    delivery_client: ReminderDeliveryClient = Depends(get_payroll_delivery_client),
) -> dict[str, Any]:
    receipts = payroll_service.notify_payslips(
        db, ctx=ctx, run_id=run_id, payload=payload, delivery_client=delivery_client
    )
    return {"notified_count": len(receipts), "receipts": receipts}


@router.patch("/payslips/{payslip_id}", response_model=PayrollRunResponse)
def update_payslip(
    payslip_id: uuid.UUID,
    payload: PayslipUpdate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> PayrollRunResponse:
    run = payroll_service.update_payslip_and_recalculate_run(
        db, ctx=ctx, payslip_id=payslip_id, payload=payload
    )
    return payroll_service.serialize_run(db, run=run)


@router.get("/payslips/{payslip_id}/pdf")
def download_payslip_pdf(
    payslip_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> Response:
    content, fname = payroll_service.generate_payslip_pdf_bytes(db, ctx=ctx, payslip_id=payslip_id)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/runs/{run_id}/export")
def export_payroll_report(
    run_id: uuid.UUID,
    format: str = "xlsx",  # noqa: A002
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> Response:
    content, media_type, fname = payroll_service.export_payroll_report_bytes(
        db, ctx=ctx, run_id=run_id, file_format=format
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )
