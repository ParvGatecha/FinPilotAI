"""Work-Order-to-Billing orchestration: upload, SO review, activities, measurements, & billing."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.financial import round_money
from app.core.security import Role, TenantContext
from app.core.storage import get_storage_client
from app.modules.accounting.automation_service import _resolve_tally_connection
from app.modules.accounting.models import TradeOrderRecord
from app.modules.audit.service import record_audit_log
from app.modules.documents import service as doc_service
from app.modules.documents.engine.llm_provider import LLMExtractor
from app.modules.documents.engine.ocr_engine import OCREngine
from app.modules.documents.models import DocumentType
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
from app.modules.reporting import aging_service
from app.modules.reporting.models import AgingInvoiceRecord, AgingSide
from app.modules.reporting.schemas import AgingInvoiceItem, PaymentReminderScheduleCreate
from app.modules.users.models import OrganizationMember
from app.modules.work_orders.models import (
    MeasurementSheetStatus,
    WorkOrderActivity,
    WorkOrderActivityStatus,
    WorkOrderBillingRecord,
    WorkOrderBillingStatus,
    WorkOrderMeasurementSheet,
    WorkOrderProject,
    WorkOrderProjectStatus,
    WorkOrderSitePhoto,
)
from app.modules.work_orders.schemas import (
    ActivityAssignRequest,
    ActivityProgressUpdateRequest,
    BillingDecisionRequest,
    GenerateBillingInvoiceRequest,
    ManagerOverviewResponse,
    MeasurementDecisionRequest,
    MeasurementSheetCreateRequest,
    PendingTaskReminderRequest,
    PendingTaskReminderResponse,
    SalesOrderReviewRequest,
    ScheduleBillingReminderRequest,
    WorkOrderActivityResponse,
    WorkOrderBillingResponse,
    WorkOrderProjectResponse,
)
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

ALLOWED_PHOTO_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
SCOPE_REGEX = re.compile(
    r"(?:Scope\s*of\s*Work|Project\s*Scope|Scope)\s*[:#-]\s*([^\n\r]{4,500})",
    re.I,
)


def _ensure_wo_workflow_definition(
    db: Session,
    *,
    ctx: TenantContext,
    code: str,
    name: str,
    resource_type: str,
    require_checker: bool,
    with_tally_post: bool = False,
) -> WorkflowDefinition:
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
            task_name=f"Verify Approval Policy ({name})",
            task_type="validate_policy",
            sequence_order=1,
            max_retries=0,
            timeout_seconds=15,
        )
    ]
    if with_tally_post:
        tasks.append(
            TaskTemplateItem(
                task_key="tally_post",
                task_name="Queue Sales Invoice Voucher to Tally",
                task_type="tally_post",
                sequence_order=2,
                max_retries=1,
                timeout_seconds=30,
            )
        )
    else:
        tasks.append(
            TaskTemplateItem(
                task_key="record_stage",
                task_name=f"Finalize {name}",
                task_type="update_ledger",
                sequence_order=2,
                max_retries=0,
                timeout_seconds=15,
            )
        )

    return wf_service.create_workflow_definition(
        db,
        ctx=ctx,
        payload=WorkflowDefinitionCreate(
            name=name,
            code=code,
            resource_type=resource_type,
            require_reviewer=True,
            require_checker=require_checker,
            allow_self_approval=False,
            amount_threshold_for_checker=Decimal("0.00"),
            tasks_template=tasks,
        ),
    )


def _get_project_for_org(
    db: Session, *, organization_id: uuid.UUID, project_id: uuid.UUID
) -> WorkOrderProject:
    proj = db.scalar(
        select(WorkOrderProject).where(
            WorkOrderProject.id == project_id,
            WorkOrderProject.organization_id == organization_id,
        )
    )
    if proj is None:
        raise NotFoundError("Work order project not found in this organization.")
    return proj


def _get_activity_for_org(
    db: Session, *, organization_id: uuid.UUID, activity_id: uuid.UUID
) -> WorkOrderActivity:
    act = db.scalar(
        select(WorkOrderActivity).where(
            WorkOrderActivity.id == activity_id,
            WorkOrderActivity.organization_id == organization_id,
        )
    )
    if act is None:
        raise NotFoundError("Work order activity not found in this organization.")
    return act


def _extract_scope_of_work(text: str, line_items: list[dict[str, Any]]) -> str:
    m = SCOPE_REGEX.search(text or "")
    if m:
        return m.group(1).strip()
    descs = [str(li.get("description") or "").strip() for li in line_items if li.get("description")]
    return "; ".join(descs) if descs else "Operational project execution scope"


def upload_work_order(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    content_type: str,
    file_bytes: bytes,
    tally_connection_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    ocr_engine: OCREngine | None = None,
    llm_extractor: LLMExtractor | None = None,
    settings: Settings | None = None,
) -> WorkOrderProject:
    doc = doc_service.ingest_and_process_document(
        db,
        ctx=ctx,
        filename=filename,
        content_type=content_type,
        file_bytes=file_bytes,
        company_id=company_id,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )
    if doc.document_type not in (DocumentType.WORK_ORDER, DocumentType.SALES_ORDER):
        raise AppError(
            message=(f"Document classified as '{doc.document_type.value}'; expected work_order."),
            code="INVALID_WORK_ORDER_DOCUMENT",
            status_code=422,
        )

    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tally_connection_id
    )
    extracted = doc.extracted_data or {}
    totals = doc.computed_totals or {}
    raw_text = doc.extracted_text or ""

    customer = extracted.get("customer") or {}
    supplier = extracted.get("supplier") or {}
    cust_name = str(customer.get("name") or supplier.get("name") or "Work Order Client").strip()
    cust_gstin = customer.get("gstin") or extracted.get("gstin")
    ext_email = customer.get("email") or customer_email
    ext_phone = customer.get("phone") or customer_phone

    wo_number = str(extracted.get("document_number") or f"WO-{str(doc.id)[:8].upper()}").strip()
    wo_date = (
        date.fromisoformat(extracted["document_date"])
        if extracted.get("document_date")
        else date.today()
    )
    terms_text = str(extracted.get("payment_terms") or "Net 30").strip()
    _, terms_days = aging_service.parse_payment_terms(terms_text)
    due_dt = (
        date.fromisoformat(extracted["due_date"])
        if extracted.get("due_date")
        else wo_date + timedelta(days=terms_days)
    )

    raw_items: list[dict[str, Any]] = list(extracted.get("line_items") or [])
    normalized_items: list[dict[str, Any]] = []
    for li in raw_items:
        qty = round_money(li.get("quantity") or "1")
        unit_price = round_money(li.get("unit_price") or li.get("taxable_amount") or "0")
        taxable = round_money(li.get("taxable_amount") or (qty * unit_price))
        normalized_items.append(
            {
                "description": str(li.get("description") or "Execution Task").strip(),
                "hsn_sac": li.get("hsn_sac"),
                "unit": "Nos",
                "quantity": f"{qty:.2f}",
                "unit_price": f"{unit_price:.2f}",
                "taxable_amount": f"{taxable:.2f}",
            }
        )

    contract_total = round_money(
        extracted.get("total_amount") or totals.get("computed_total") or "0"
    )
    if contract_total <= 0 and normalized_items:
        contract_total = round_money(
            sum((Decimal(i["taxable_amount"]) for i in normalized_items), Decimal("0"))
        )

    scope_text = _extract_scope_of_work(raw_text, normalized_items)

    # Generate draft Sales Order pending mandatory human review
    draft_so = TradeOrderRecord(
        organization_id=ctx.organization_id,
        source_document_id=doc.id,
        order_type="sales_order",
        order_number=f"SO-{wo_number}",
        order_date=wo_date,
        due_date=due_dt,
        party_name=cust_name,
        party_gstin=cust_gstin,
        line_items=normalized_items,
        total_amount=contract_total,
        status="pending_review",
    )
    db.add(draft_so)
    db.flush()

    so_defn = _ensure_wo_workflow_definition(
        db,
        ctx=ctx,
        code="work-order-so-review",
        name="Work Order Sales Order Review",
        resource_type="trade_order",
        require_checker=False,
    )
    so_wf = wf_service.create_workflow_instance(
        db,
        ctx=ctx,
        payload=WorkflowInstanceCreate(
            definition_id=so_defn.id,
            company_id=company_id or (conn.company_id if conn else None),
            resource_type="trade_order",
            resource_id=draft_so.id,
            title=f"Review Draft Sales Order: SO-{wo_number} ({cust_name})",
            amount=contract_total,
            payload={"work_order_number": wo_number, "draft_sales_order_id": str(draft_so.id)},
            submit_immediately=True,
        ),
    )

    project = WorkOrderProject(
        organization_id=ctx.organization_id,
        source_document_id=doc.id,
        draft_sales_order_id=draft_so.id,
        sales_order_workflow_id=so_wf.id,
        tally_connection_id=conn.id if conn else None,
        created_by_user_id=ctx.user_id,
        work_order_number=wo_number,
        work_order_date=wo_date,
        due_date=due_dt,
        customer_name=cust_name,
        customer_gstin=cust_gstin,
        customer_email=ext_email,
        customer_phone=ext_phone,
        scope_of_work=scope_text,
        payment_terms=terms_text,
        line_items=normalized_items,
        total_contract_value=contract_total,
        status=WorkOrderProjectStatus.PENDING_SALES_ORDER_REVIEW,
    )
    db.add(project)
    db.flush()

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="work_order.uploaded",
        resource_type="work_order_project",
        resource_id=project.id,
        after_state={"work_order_number": wo_number, "customer": cust_name},
    )
    db.commit()
    db.refresh(project)
    return project


def review_draft_sales_order(
    db: Session,
    *,
    ctx: TenantContext,
    project_id: uuid.UUID,
    payload: SalesOrderReviewRequest,
) -> WorkOrderProject:
    project = _get_project_for_org(db, organization_id=ctx.organization_id, project_id=project_id)
    if project.status != WorkOrderProjectStatus.PENDING_SALES_ORDER_REVIEW:
        raise ConflictError(
            f"Draft sales order already reviewed (project status: '{project.status.value}')."
        )
    assert project.sales_order_workflow_id is not None

    draft_so = (
        db.scalar(
            select(TradeOrderRecord).where(TradeOrderRecord.id == project.draft_sales_order_id)
        )
        if project.draft_sales_order_id
        else None
    )

    if not payload.approve:
        wf_service.reject_or_request_correction(
            db,
            ctx=ctx,
            instance_id=project.sales_order_workflow_id,
            payload=WorkflowRejectRequest(
                reason=payload.reason or "Draft sales order rejected during human review.",
                comment=payload.comment,
            ),
        )
        if draft_so:
            draft_so.status = "rejected"
        project.status = WorkOrderProjectStatus.SALES_ORDER_REJECTED
        db.commit()
        db.refresh(project)
        return project

    wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=project.sales_order_workflow_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    if draft_so:
        draft_so.status = "approved"

    # Generate executable Activity Checklist from extracted Work Order line items / scope
    default_due = date.today() + timedelta(days=payload.default_activity_due_days)
    items_for_tasks = project.line_items or [
        {
            "description": project.scope_of_work,
            "quantity": "1.00",
            "unit_price": f"{project.total_contract_value:.2f}",
            "unit": "Lot",
        }
    ]
    for idx, item in enumerate(items_for_tasks, start=1):
        db.add(
            WorkOrderActivity(
                organization_id=ctx.organization_id,
                project_id=project.id,
                sequence_order=idx,
                title=str(item.get("description") or f"Activity {idx}")[:250],
                scope_description=project.scope_of_work,
                unit=str(item.get("unit") or "Nos")[:32],
                planned_quantity=round_money(item.get("quantity") or "1"),
                completed_quantity=Decimal("0.0000"),
                unit_price=round_money(item.get("unit_price") or "0"),
                due_date=default_due,
                status=WorkOrderActivityStatus.PENDING,
            )
        )

    project.status = WorkOrderProjectStatus.IN_PROGRESS
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="work_order.sales_order_approved",
        resource_type="work_order_project",
        resource_id=project.id,
        after_state={"activity_count": len(items_for_tasks)},
    )
    db.commit()
    db.refresh(project)
    return project


def assign_activity(
    db: Session,
    *,
    ctx: TenantContext,
    activity_id: uuid.UUID,
    payload: ActivityAssignRequest,
) -> WorkOrderActivity:
    act = _get_activity_for_org(db, organization_id=ctx.organization_id, activity_id=activity_id)
    member = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == ctx.organization_id,
            OrganizationMember.user_id == payload.employee_user_id,
            OrganizationMember.is_active.is_(True),
        )
    )
    if member is None:
        raise NotFoundError("Target employee is not an active member of this organization.")

    prev_emp = act.assigned_employee_id
    act.assigned_employee_id = payload.employee_user_id
    if payload.due_date is not None:
        act.due_date = payload.due_date
    if act.status == WorkOrderActivityStatus.PENDING:
        act.status = WorkOrderActivityStatus.ASSIGNED
    if payload.notes:
        act.remarks = payload.notes

    proj = _get_project_for_org(db, organization_id=ctx.organization_id, project_id=act.project_id)
    reassigned = prev_emp is not None and prev_emp != payload.employee_user_id
    create_notification(
        db,
        organization_id=ctx.organization_id,
        recipient_user_id=payload.employee_user_id,
        event_type="work_order.task_assigned",
        title=(
            f"{'Reassigned' if reassigned else 'New'} Task ({proj.work_order_number}): {act.title}"
        ),
        message=(
            f"Assigned {act.title} (Planned: {act.planned_quantity:.2f} {act.unit}, "
            f"Due: {act.due_date.isoformat() if act.due_date else 'TBD'})."
        ),
        resource_type="work_order_activity",
        resource_id=act.id,
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="work_order.activity_reassigned" if reassigned else "work_order.activity_assigned",
        resource_type="work_order_activity",
        resource_id=act.id,
        before_state={"assigned_employee_id": str(prev_emp) if prev_emp else None},
        after_state={"assigned_employee_id": str(payload.employee_user_id)},
    )
    db.commit()
    db.refresh(act)
    return act


def send_pending_task_reminders(
    db: Session,
    *,
    ctx: TenantContext,
    project_id: uuid.UUID,
    payload: PendingTaskReminderRequest,
) -> PendingTaskReminderResponse:
    proj = _get_project_for_org(db, organization_id=ctx.organization_id, project_id=project_id)
    ref_date = payload.as_of_date or date.today()

    open_acts = list(
        db.scalars(
            select(WorkOrderActivity).where(
                WorkOrderActivity.project_id == proj.id,
                WorkOrderActivity.organization_id == ctx.organization_id,
                WorkOrderActivity.status.in_(
                    [
                        WorkOrderActivityStatus.PENDING,
                        WorkOrderActivityStatus.ASSIGNED,
                        WorkOrderActivityStatus.IN_PROGRESS,
                        WorkOrderActivityStatus.BLOCKED,
                    ]
                ),
            )
        ).all()
    )

    reminded_ids: list[uuid.UUID] = []
    skipped_dup = 0
    now = datetime.now(UTC)

    for act in open_acts:
        is_overdue = act.due_date is not None and act.due_date <= ref_date
        if not payload.include_upcoming and not is_overdue:
            continue
        if act.last_reminded_at is not None and act.last_reminded_at.date() == ref_date:
            skipped_dup += 1
            continue

        recipient = act.assigned_employee_id or proj.created_by_user_id
        create_notification(
            db,
            organization_id=ctx.organization_id,
            recipient_user_id=recipient,
            event_type="work_order.task_overdue_reminder",
            title=f"Pending Task Reminder ({proj.work_order_number}): {act.title}",
            message=(
                f"Activity '{act.title}' status is {act.status.value} "
                f"(Due: {act.due_date.isoformat() if act.due_date else 'N/A'})."
            ),
            resource_type="work_order_activity",
            resource_id=act.id,
        )
        act.last_reminded_at = now
        reminded_ids.append(act.id)

    db.commit()
    return PendingTaskReminderResponse(
        reminded_count=len(reminded_ids),
        skipped_duplicate_count=skipped_dup,
        reminded_activity_ids=reminded_ids,
    )


def _assert_employee_can_act(ctx: TenantContext, act: WorkOrderActivity) -> None:
    if ctx.role == Role.EMPLOYEE and act.assigned_employee_id != ctx.user_id:
        raise ForbiddenError("Employees can only update activities assigned directly to them.")


def update_activity_progress(
    db: Session,
    *,
    ctx: TenantContext,
    activity_id: uuid.UUID,
    payload: ActivityProgressUpdateRequest,
) -> WorkOrderActivity:
    act = _get_activity_for_org(db, organization_id=ctx.organization_id, activity_id=activity_id)
    _assert_employee_can_act(ctx, act)

    if payload.completed_quantity is not None:
        act.completed_quantity = round_money(payload.completed_quantity)
    if payload.remarks is not None:
        act.remarks = payload.remarks.strip() or None
    if payload.status is not None:
        act.status = payload.status
    elif payload.completed_quantity is not None and act.completed_quantity >= act.planned_quantity:
        act.status = WorkOrderActivityStatus.COMPLETED
    elif act.status == WorkOrderActivityStatus.ASSIGNED:
        act.status = WorkOrderActivityStatus.IN_PROGRESS

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="work_order.activity_updated",
        resource_type="work_order_activity",
        resource_id=act.id,
        after_state={
            "status": act.status.value,
            "completed_quantity": str(act.completed_quantity),
        },
    )
    db.commit()
    db.refresh(act)
    return act


def upload_activity_photo(
    db: Session,
    *,
    ctx: TenantContext,
    activity_id: uuid.UUID,
    filename: str,
    content_type: str,
    file_bytes: bytes,
    caption: str | None = None,
    settings: Settings | None = None,
) -> WorkOrderSitePhoto:
    act = _get_activity_for_org(db, organization_id=ctx.organization_id, activity_id=activity_id)
    _assert_employee_can_act(ctx, act)

    if not file_bytes:
        raise AppError("Uploaded photo is empty.", code="EMPTY_FILE", status_code=400)
    if content_type.lower() not in ALLOWED_PHOTO_TYPES and not filename.lower().endswith(
        (".png", ".jpg", ".jpeg", ".webp")
    ):
        raise AppError("Site photos must be PNG, JPEG, or WEBP images.", status_code=400)

    cfg = settings or get_settings()
    photo_id = uuid.uuid4()
    ext = Path(filename).suffix.lower() or ".png"
    object_path = f"work_order_photos/{ctx.organization_id}/{photo_id}{ext}"
    storage_key = get_storage_client(cfg).put_bytes(
        object_path=object_path,
        content=file_bytes,
        content_type=content_type or "image/png",
    )

    photo = WorkOrderSitePhoto(
        id=photo_id,
        organization_id=ctx.organization_id,
        project_id=act.project_id,
        activity_id=act.id,
        uploaded_by_user_id=ctx.user_id,
        filename=Path(filename).name,
        content_type=content_type or "image/png",
        file_size_bytes=len(file_bytes),
        file_sha256=hashlib.sha256(file_bytes).hexdigest(),
        storage_path=storage_key,
        caption=caption,
    )
    db.add(photo)
    db.commit()
    db.refresh(photo)
    return photo


def create_measurement_sheet(
    db: Session,
    *,
    ctx: TenantContext,
    project_id: uuid.UUID,
    payload: MeasurementSheetCreateRequest,
) -> WorkOrderMeasurementSheet:
    proj = _get_project_for_org(db, organization_id=ctx.organization_id, project_id=project_id)
    if proj.status in (
        WorkOrderProjectStatus.PENDING_SALES_ORDER_REVIEW,
        WorkOrderProjectStatus.SALES_ORDER_REJECTED,
    ):
        raise AppError(
            "Cannot generate a measurement sheet before draft Sales Order approval.",
            status_code=422,
        )

    acts = list(
        db.scalars(
            select(WorkOrderActivity)
            .where(
                WorkOrderActivity.project_id == proj.id,
                WorkOrderActivity.organization_id == ctx.organization_id,
            )
            .order_by(WorkOrderActivity.sequence_order.asc())
        ).all()
    )
    overrides = {item.activity_id: item.measured_quantity for item in (payload.lines or [])}

    lines_out: list[dict[str, Any]] = []
    taxable_sum = Decimal("0.0000")
    for a in acts:
        qty = round_money(overrides.get(a.id, a.completed_quantity))
        if qty <= 0:
            continue
        amt = round_money(qty * a.unit_price)
        taxable_sum += amt
        lines_out.append(
            {
                "activity_id": str(a.id),
                "title": a.title,
                "unit": a.unit,
                "planned_quantity": f"{a.planned_quantity:.2f}",
                "measured_quantity": f"{qty:.2f}",
                "unit_price": f"{a.unit_price:.2f}",
                "taxable_amount": f"{amt:.2f}",
            }
        )

    if not lines_out or taxable_sum <= Decimal("0.00"):
        raise AppError(
            "At least one activity with completed/measured quantity > 0 is required.",
            code="ZERO_MEASUREMENT",
            status_code=422,
        )

    taxable_sum = round_money(taxable_sum)
    gst_amt = round_money(taxable_sum * payload.gst_rate / Decimal("100.00"))
    total_amt = round_money(taxable_sum + gst_amt)

    prior_revs = list(
        db.scalars(
            select(WorkOrderMeasurementSheet.revision_number).where(
                WorkOrderMeasurementSheet.project_id == proj.id,
                WorkOrderMeasurementSheet.organization_id == ctx.organization_id,
            )
        ).all()
    )
    next_rev = (max(prior_revs) + 1) if prior_revs else 1

    ms = WorkOrderMeasurementSheet(
        organization_id=ctx.organization_id,
        project_id=proj.id,
        revision_number=next_rev,
        submitted_by_user_id=ctx.user_id,
        line_measurements=lines_out,
        taxable_amount=taxable_sum,
        gst_rate=payload.gst_rate,
        gst_amount=gst_amt,
        total_amount=total_amt,
        notes=payload.notes,
        status=MeasurementSheetStatus.PENDING_APPROVAL,
    )
    db.add(ms)
    db.flush()

    ms_defn = _ensure_wo_workflow_definition(
        db,
        ctx=ctx,
        code="work-order-measurement-approval",
        name="Measurement Sheet Approval",
        resource_type="work_order_measurement",
        require_checker=False,
    )
    ms_wf = wf_service.create_workflow_instance(
        db,
        ctx=ctx,
        payload=WorkflowInstanceCreate(
            definition_id=ms_defn.id,
            resource_type="work_order_measurement",
            resource_id=ms.id,
            title=f"Approve Measurement Sheet Rev {next_rev}: {proj.work_order_number}",
            amount=total_amt,
            payload={"measurement_sheet_id": str(ms.id), "revision": next_rev},
            submit_immediately=True,
        ),
    )
    ms.workflow_instance_id = ms_wf.id
    proj.status = WorkOrderProjectStatus.MEASUREMENT_SUBMITTED
    db.commit()
    db.refresh(ms)
    return ms


def decide_measurement_sheet(
    db: Session,
    *,
    ctx: TenantContext,
    measurement_id: uuid.UUID,
    payload: MeasurementDecisionRequest,
) -> WorkOrderMeasurementSheet:
    ms = db.scalar(
        select(WorkOrderMeasurementSheet).where(
            WorkOrderMeasurementSheet.id == measurement_id,
            WorkOrderMeasurementSheet.organization_id == ctx.organization_id,
        )
    )
    if ms is None:
        raise NotFoundError("Measurement sheet not found in this organization.")
    if ms.status != MeasurementSheetStatus.PENDING_APPROVAL:
        raise ConflictError(f"Measurement sheet already '{ms.status.value}'.")

    proj = _get_project_for_org(db, organization_id=ctx.organization_id, project_id=ms.project_id)
    assert ms.workflow_instance_id is not None

    if not payload.approve:
        wf_service.reject_or_request_correction(
            db,
            ctx=ctx,
            instance_id=ms.workflow_instance_id,
            payload=WorkflowRejectRequest(
                reason=payload.reason or "Measurement quantities require revision.",
                comment=payload.comment,
            ),
        )
        ms.status = MeasurementSheetStatus.REJECTED
        ms.rejection_reason = payload.reason or "Rejected by manager"
        proj.status = WorkOrderProjectStatus.IN_PROGRESS
        db.commit()
        db.refresh(ms)
        return ms

    wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=ms.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    ms.status = MeasurementSheetStatus.APPROVED
    ms.approved_by_user_id = ctx.user_id
    ms.approved_at = datetime.now(UTC)
    proj.status = WorkOrderProjectStatus.READY_FOR_BILLING
    db.commit()
    db.refresh(ms)
    return ms


def generate_draft_sales_invoice(
    db: Session,
    *,
    ctx: TenantContext,
    measurement_id: uuid.UUID,
    payload: GenerateBillingInvoiceRequest,
) -> WorkOrderBillingRecord:
    ms = db.scalar(
        select(WorkOrderMeasurementSheet).where(
            WorkOrderMeasurementSheet.id == measurement_id,
            WorkOrderMeasurementSheet.organization_id == ctx.organization_id,
        )
    )
    if ms is None:
        raise NotFoundError("Measurement sheet not found in this organization.")
    if ms.status != MeasurementSheetStatus.APPROVED:
        raise AppError(
            message="Measurement sheet must be approved before generating a draft sales invoice.",
            code="MEASUREMENT_NOT_APPROVED",
            status_code=422,
        )

    proj = _get_project_for_org(db, organization_id=ctx.organization_id, project_id=ms.project_id)
    inv_date = payload.invoice_date or date.today()
    _, terms_days = aging_service.parse_payment_terms(proj.payment_terms)
    due_dt = inv_date + timedelta(days=terms_days)
    inv_num = (payload.invoice_number or f"INV-{proj.work_order_number}-R{ms.revision_number}")[
        :120
    ]

    cgst = Decimal("0.0000")
    sgst = Decimal("0.0000")
    igst = Decimal("0.0000")
    if ms.gst_amount > Decimal("0.00"):
        if payload.intra_state:
            cgst = round_money(ms.gst_amount / Decimal("2.0"))
            sgst = round_money(ms.gst_amount - cgst)
        else:
            igst = round_money(ms.gst_amount)

    # Create Tally Sales Voucher draft if active Tally connection + synced ledgers are available
    tally_voucher_id: uuid.UUID | None = None
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=proj.tally_connection_id
    )
    if conn is not None:
        ledgers_low = {
            m.name.strip().lower(): m.name
            for m in db.scalars(
                select(TallyMasterRecord).where(
                    TallyMasterRecord.organization_id == ctx.organization_id,
                    TallyMasterRecord.connection_id == conn.id,
                    TallyMasterRecord.master_type == "ledger",
                )
            ).all()
        }
        cust_ledger = ledgers_low.get(
            (payload.customer_ledger_name or proj.customer_name).strip().lower()
        )
        sales_ledger = ledgers_low.get(
            (payload.sales_ledger_name or "Sales Account").strip().lower()
        )
        tax_entries: list[TallyVoucherEntryInput] = []
        tax_ok = True
        if cgst > 0:
            l_cgst = ledgers_low.get("output cgst")
            if l_cgst:
                tax_entries.append(
                    TallyVoucherEntryInput(ledger_name=l_cgst, amount=cgst, is_debit=False)
                )
            else:
                tax_ok = False
        if sgst > 0:
            l_sgst = ledgers_low.get("output sgst")
            if l_sgst:
                tax_entries.append(
                    TallyVoucherEntryInput(ledger_name=l_sgst, amount=sgst, is_debit=False)
                )
            else:
                tax_ok = False
        if igst > 0:
            l_igst = ledgers_low.get("output igst")
            if l_igst:
                tax_entries.append(
                    TallyVoucherEntryInput(ledger_name=l_igst, amount=igst, is_debit=False)
                )
            else:
                tax_ok = False

        if cust_ledger and sales_ledger and tax_ok:
            vch = tally_service.create_draft_voucher(
                db,
                ctx=ctx,
                payload=TallyVoucherDraftCreate(
                    connection_id=conn.id,
                    company_id=conn.company_id,
                    voucher_type=TallyVoucherType.SALES,
                    external_reference=inv_num,
                    voucher_date=inv_date,
                    party_ledger_name=cust_ledger,
                    narration=(
                        f"WO Billing {proj.work_order_number} Rev {ms.revision_number} | "
                        f"Terms: {proj.payment_terms or 'Net 30'}"
                    ),
                    total_amount=ms.total_amount,
                    gst_applicable=(cgst + sgst + igst) > 0,
                    party_gstin=proj.customer_gstin,
                    place_of_supply="Maharashtra" if (cgst + sgst + igst) > 0 else None,
                    cgst_amount=cgst,
                    sgst_amount=sgst,
                    igst_amount=igst,
                    entries=[
                        TallyVoucherEntryInput(
                            ledger_name=cust_ledger, amount=ms.total_amount, is_debit=True
                        ),
                        TallyVoucherEntryInput(
                            ledger_name=sales_ledger, amount=ms.taxable_amount, is_debit=False
                        ),
                        *tax_entries,
                    ],
                    request_approval=False,
                ),
            )
            tally_voucher_id = vch.id

    inv_defn = _ensure_wo_workflow_definition(
        db,
        ctx=ctx,
        code="work-order-invoice-tally" if tally_voucher_id else "work-order-invoice-local",
        name="Work Order Sales Invoice Approval",
        resource_type="tally_voucher" if tally_voucher_id else "work_order_billing",
        require_checker=True,
        with_tally_post=bool(tally_voucher_id),
    )
    billing_id = uuid.uuid4()
    wf = wf_service.create_workflow_instance(
        db,
        ctx=ctx,
        payload=WorkflowInstanceCreate(
            definition_id=inv_defn.id,
            resource_type="tally_voucher" if tally_voucher_id else "work_order_billing",
            resource_id=tally_voucher_id or billing_id,
            title=f"Approve WO Invoice {inv_num}: {proj.customer_name}",
            amount=ms.total_amount,
            assigned_reviewer_id=payload.assigned_reviewer_id,
            assigned_checker_id=payload.assigned_checker_id,
            payload={
                "tally_voucher_id": str(tally_voucher_id) if tally_voucher_id else None,
                "work_order_project_id": str(proj.id),
                "invoice_number": inv_num,
            },
            submit_immediately=True,
        ),
    )
    if tally_voucher_id is not None:
        v_rec = db.scalar(select(TallyVoucher).where(TallyVoucher.id == tally_voucher_id))
        if v_rec:
            v_rec.approval_request_id = wf.approval_request_id
            v_rec.posting_status = TallyVoucherPostingStatus.PENDING_APPROVAL

    billing = WorkOrderBillingRecord(
        id=billing_id,
        organization_id=ctx.organization_id,
        project_id=proj.id,
        measurement_sheet_id=ms.id,
        tally_voucher_id=tally_voucher_id,
        workflow_instance_id=wf.id,
        invoice_number=inv_num,
        invoice_date=inv_date,
        due_date=due_dt,
        taxable_amount=ms.taxable_amount,
        cgst_amount=cgst,
        sgst_amount=sgst,
        igst_amount=igst,
        total_amount=ms.total_amount,
        status=WorkOrderBillingStatus.PENDING_REVIEWER,
    )
    db.add(billing)
    proj.status = WorkOrderProjectStatus.INVOICE_PENDING_APPROVAL
    db.commit()
    db.refresh(billing)
    return billing


def _get_billing_for_org(
    db: Session, *, organization_id: uuid.UUID, billing_id: uuid.UUID
) -> WorkOrderBillingRecord:
    rec = db.scalar(
        select(WorkOrderBillingRecord).where(
            WorkOrderBillingRecord.id == billing_id,
            WorkOrderBillingRecord.organization_id == organization_id,
        )
    )
    if rec is None:
        raise NotFoundError("Work order billing invoice not found in this organization.")
    return rec


def _sync_billing_receivable(
    db: Session, *, ctx: TenantContext, billing: WorkOrderBillingRecord, proj: WorkOrderProject
) -> uuid.UUID:
    aging_service.sync_aging_from_tally(db, ctx=ctx)
    aging_rec = db.scalar(
        select(AgingInvoiceRecord).where(
            AgingInvoiceRecord.organization_id == ctx.organization_id,
            AgingInvoiceRecord.side == AgingSide.RECEIVABLE,
            AgingInvoiceRecord.invoice_number == billing.invoice_number,
        )
    )
    if aging_rec is None:
        terms_label, terms_days = aging_service.parse_payment_terms(proj.payment_terms)
        aging_rec = AgingInvoiceRecord(
            organization_id=ctx.organization_id,
            tally_connection_id=proj.tally_connection_id,
            tally_voucher_id=billing.tally_voucher_id,
            side=AgingSide.RECEIVABLE,
            party_name=proj.customer_name,
            invoice_number=billing.invoice_number,
            invoice_date=billing.invoice_date,
            payment_terms_text=terms_label,
            payment_terms_days=terms_days,
            due_date=billing.due_date,
            original_amount=billing.total_amount,
            paid_amount=Decimal("0.0000"),
            outstanding_amount=billing.total_amount,
            status="open",
            source_narration=f"Work Order {proj.work_order_number}",
        )
        db.add(aging_rec)
        db.flush()
    billing.aging_invoice_id = aging_rec.id
    return aging_rec.id


def reviewer_approve_billing(
    db: Session,
    *,
    ctx: TenantContext,
    billing_id: uuid.UUID,
    payload: BillingDecisionRequest,
) -> WorkOrderBillingRecord:
    billing = _get_billing_for_org(db, organization_id=ctx.organization_id, billing_id=billing_id)
    assert billing.workflow_instance_id is not None
    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=billing.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    billing.status = (
        WorkOrderBillingStatus.PENDING_CHECKER
        if wf.status == WorkflowStatus.CHECKER_APPROVAL
        else WorkOrderBillingStatus.APPROVED
    )
    db.commit()
    db.refresh(billing)
    return billing


def checker_approve_billing(
    db: Session,
    *,
    ctx: TenantContext,
    billing_id: uuid.UUID,
    payload: BillingDecisionRequest,
    idempotency_key: str,
) -> WorkOrderBillingRecord:
    billing = _get_billing_for_org(db, organization_id=ctx.organization_id, billing_id=billing_id)
    assert billing.workflow_instance_id is not None
    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=billing.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    if wf.status != WorkflowStatus.APPROVED:
        raise AppError("Invoice approval workflow did not reach approved state.", status_code=409)

    executed_wf, _ = wf_executor.execute_workflow_instance(
        db,
        ctx=ctx,
        instance_id=wf.id,
        idempotency_key=idempotency_key,
    )
    proj = _get_project_for_org(
        db, organization_id=ctx.organization_id, project_id=billing.project_id
    )
    if executed_wf.status == WorkflowStatus.FAILED:
        billing.status = WorkOrderBillingStatus.FAILED
        billing.posting_result = {"status": "failed", "workflow_status": executed_wf.status.value}
    else:
        billing.status = WorkOrderBillingStatus.APPROVED
        billing.posting_result = {
            "status": "queued_for_tally" if billing.tally_voucher_id else "approved",
            "workflow_status": executed_wf.status.value,
        }
        proj.status = WorkOrderProjectStatus.BILLED
        _sync_billing_receivable(db, ctx=ctx, billing=billing, proj=proj)

    db.commit()
    db.refresh(billing)
    return billing


def reject_billing(
    db: Session,
    *,
    ctx: TenantContext,
    billing_id: uuid.UUID,
    payload: BillingDecisionRequest,
) -> WorkOrderBillingRecord:
    billing = _get_billing_for_org(db, organization_id=ctx.organization_id, billing_id=billing_id)
    assert billing.workflow_instance_id is not None
    wf_service.reject_or_request_correction(
        db,
        ctx=ctx,
        instance_id=billing.workflow_instance_id,
        payload=WorkflowRejectRequest(
            reason=payload.reason or "Sales invoice draft rejected during approval.",
            comment=payload.comment,
        ),
    )
    billing.status = WorkOrderBillingStatus.REJECTED
    proj = _get_project_for_org(
        db, organization_id=ctx.organization_id, project_id=billing.project_id
    )
    proj.status = WorkOrderProjectStatus.READY_FOR_BILLING
    db.commit()
    db.refresh(billing)
    return billing


def schedule_billing_payment_reminder(
    db: Session,
    *,
    ctx: TenantContext,
    billing_id: uuid.UUID,
    payload: ScheduleBillingReminderRequest,
) -> tuple[uuid.UUID, Any]:
    billing = _get_billing_for_org(db, organization_id=ctx.organization_id, billing_id=billing_id)
    proj = _get_project_for_org(
        db, organization_id=ctx.organization_id, project_id=billing.project_id
    )
    aging_id = billing.aging_invoice_id or _sync_billing_receivable(
        db, ctx=ctx, billing=billing, proj=proj
    )
    rem = aging_service.schedule_payment_reminder(
        db,
        ctx=ctx,
        payload=PaymentReminderScheduleCreate(
            aging_invoice_id=aging_id,
            channel=payload.channel,
            recipient=payload.recipient,
            reminder_kind=payload.reminder_kind,
            scheduled_for=payload.scheduled_for,
        ),
    )
    return billing.id, rem


def serialize_project(db: Session, *, proj: WorkOrderProject) -> WorkOrderProjectResponse:
    acts = list(
        db.scalars(
            select(WorkOrderActivity)
            .where(
                WorkOrderActivity.project_id == proj.id,
                WorkOrderActivity.organization_id == proj.organization_id,
            )
            .order_by(WorkOrderActivity.sequence_order.asc())
        ).all()
    )
    photos = list(
        db.scalars(
            select(WorkOrderSitePhoto)
            .where(
                WorkOrderSitePhoto.project_id == proj.id,
                WorkOrderSitePhoto.organization_id == proj.organization_id,
            )
            .order_by(WorkOrderSitePhoto.created_at.desc())
        ).all()
    )
    photos_by_act: dict[uuid.UUID, list[WorkOrderSitePhoto]] = {}
    for ph in photos:
        photos_by_act.setdefault(ph.activity_id, []).append(ph)

    act_responses: list[WorkOrderActivityResponse] = []
    planned_sum = Decimal("0")
    completed_sum = Decimal("0")
    for a in acts:
        planned_sum += a.planned_quantity
        completed_sum += min(a.completed_quantity, a.planned_quantity)
        ar = WorkOrderActivityResponse.model_validate(a)
        ar.photos = photos_by_act.get(a.id, [])  # type: ignore[assignment]
        act_responses.append(ar)

    pct = round(float(completed_sum / planned_sum * 100), 1) if planned_sum > 0 else 0.0

    sheets = list(
        db.scalars(
            select(WorkOrderMeasurementSheet)
            .where(
                WorkOrderMeasurementSheet.project_id == proj.id,
                WorkOrderMeasurementSheet.organization_id == proj.organization_id,
            )
            .order_by(WorkOrderMeasurementSheet.revision_number.desc())
        ).all()
    )
    bills = list(
        db.scalars(
            select(WorkOrderBillingRecord)
            .where(
                WorkOrderBillingRecord.project_id == proj.id,
                WorkOrderBillingRecord.organization_id == proj.organization_id,
            )
            .order_by(WorkOrderBillingRecord.created_at.desc())
        ).all()
    )
    bill_responses: list[WorkOrderBillingResponse] = []
    for b in bills:
        br = WorkOrderBillingResponse.model_validate(b)
        if b.aging_invoice_id:
            ar_rec = db.scalar(
                select(AgingInvoiceRecord).where(AgingInvoiceRecord.id == b.aging_invoice_id)
            )
            if ar_rec:
                over_d, until_d, bucket = aging_service.categorize_aging(
                    as_of_date=date.today(), due_date=ar_rec.due_date
                )
                ai = AgingInvoiceItem.model_validate(ar_rec)
                ai.overdue_days = over_d
                ai.days_until_due = until_d
                ai.aging_bucket = bucket
                br.receivable_aging = ai
        bill_responses.append(br)

    resp = WorkOrderProjectResponse.model_validate(proj)
    resp.completion_percentage = pct
    resp.activities = act_responses
    resp.measurement_sheets = sheets  # type: ignore[assignment]
    resp.billings = bill_responses
    return resp


def get_manager_overview(db: Session, *, ctx: TenantContext) -> ManagerOverviewResponse:
    projects = list(
        db.scalars(
            select(WorkOrderProject)
            .where(WorkOrderProject.organization_id == ctx.organization_id)
            .order_by(WorkOrderProject.created_at.desc())
        ).all()
    )
    serialized = [serialize_project(db, proj=p) for p in projects]
    pending_acts = sum(
        1 for p in serialized for a in p.activities if a.status != WorkOrderActivityStatus.COMPLETED
    )
    pending_ms = sum(
        1
        for p in serialized
        for m in p.measurement_sheets
        if m.status == MeasurementSheetStatus.PENDING_APPROVAL
    )
    billed_total = round_money(
        sum(
            (
                b.total_amount
                for p in serialized
                for b in p.billings
                if b.status in (WorkOrderBillingStatus.APPROVED, WorkOrderBillingStatus.POSTED)
            ),
            Decimal("0.00"),
        )
    )
    return ManagerOverviewResponse(
        total_projects=len(serialized),
        pending_sales_order_reviews=sum(
            1 for p in serialized if p.status == WorkOrderProjectStatus.PENDING_SALES_ORDER_REVIEW
        ),
        active_projects=sum(
            1 for p in serialized if p.status == WorkOrderProjectStatus.IN_PROGRESS
        ),
        pending_activities=pending_acts,
        pending_measurements=pending_ms,
        billed_value_total=billed_total,
        projects=serialized,
    )
