"""FastAPI router for Work-Order-to-Billing lifecycle, employee field app, & manager views."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, Header, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.security import (
    Permission,
    TenantContext,
    get_current_tenant_context,
    require_permission,
)
from app.core.storage import get_storage_client
from app.modules.documents.engine.llm_provider import LLMExtractor
from app.modules.documents.engine.ocr_engine import OCREngine
from app.modules.documents.router import get_llm_extractor, get_ocr_engine
from app.modules.reporting.schemas import PaymentReminderResponse
from app.modules.work_orders import service
from app.modules.work_orders.models import (
    WorkOrderActivity,
    WorkOrderMeasurementSheet,
    WorkOrderProject,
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
    WorkOrderMeasurementResponse,
    WorkOrderProjectResponse,
    WorkOrderReminderScheduleResult,
    WorkOrderSitePhotoResponse,
)

router = APIRouter(prefix="/work-orders", tags=["work-orders"])


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "work_orders",
        "status": "active",
        "description": "Work-order extraction, execution tracking, measurement sheets, & billing.",
    }


@router.get("/overview", response_model=ManagerOverviewResponse)
def get_manager_overview(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> ManagerOverviewResponse:
    return service.get_manager_overview(db, ctx=ctx)


@router.get("/my-tasks", response_model=list[WorkOrderActivityResponse])
def list_my_assigned_tasks(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkOrderActivityResponse]:
    acts = list(
        db.scalars(
            select(WorkOrderActivity)
            .where(
                WorkOrderActivity.organization_id == ctx.organization_id,
                WorkOrderActivity.assigned_employee_id == ctx.user_id,
            )
            .order_by(WorkOrderActivity.due_date.asc(), WorkOrderActivity.sequence_order.asc())
        ).all()
    )
    out: list[WorkOrderActivityResponse] = []
    for a in acts:
        photos = list(
            db.scalars(
                select(WorkOrderSitePhoto).where(
                    WorkOrderSitePhoto.activity_id == a.id,
                    WorkOrderSitePhoto.organization_id == ctx.organization_id,
                )
            ).all()
        )
        item = WorkOrderActivityResponse.model_validate(a)
        item.photos = photos  # type: ignore[assignment]
        out.append(item)
    return out


@router.post(
    "/upload",
    response_model=WorkOrderProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_work_order_document(
    file: UploadFile = File(...),
    tally_connection_id: uuid.UUID | None = Form(default=None),
    company_id: uuid.UUID | None = Form(default=None),
    customer_email: str | None = Form(default=None),
    customer_phone: str | None = Form(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
    ocr_engine: OCREngine = Depends(get_ocr_engine),
    llm_extractor: LLMExtractor = Depends(get_llm_extractor),
    settings: Settings = Depends(get_settings),
) -> WorkOrderProjectResponse:
    raw = await file.read()
    proj = service.upload_work_order(
        db,
        ctx=ctx,
        filename=file.filename or "work_order.pdf",
        content_type=file.content_type or "application/pdf",
        file_bytes=raw,
        tally_connection_id=tally_connection_id,
        company_id=company_id,
        customer_email=customer_email,
        customer_phone=customer_phone,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )
    return service.serialize_project(db, proj=proj)


@router.get("/projects", response_model=list[WorkOrderProjectResponse])
def list_work_order_projects(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[WorkOrderProjectResponse]:
    projects = list(
        db.scalars(
            select(WorkOrderProject)
            .where(WorkOrderProject.organization_id == ctx.organization_id)
            .order_by(WorkOrderProject.created_at.desc())
        ).all()
    )
    return [service.serialize_project(db, proj=p) for p in projects]


@router.get("/projects/{project_id}", response_model=WorkOrderProjectResponse)
def get_work_order_project(
    project_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> WorkOrderProjectResponse:
    proj = db.scalar(
        select(WorkOrderProject).where(
            WorkOrderProject.id == project_id,
            WorkOrderProject.organization_id == ctx.organization_id,
        )
    )
    if proj is None:
        raise NotFoundError("Work order project not found.")
    return service.serialize_project(db, proj=proj)


@router.post("/projects/{project_id}/review-sales-order", response_model=WorkOrderProjectResponse)
def review_draft_sales_order(
    project_id: uuid.UUID,
    payload: SalesOrderReviewRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> WorkOrderProjectResponse:
    proj = service.review_draft_sales_order(db, ctx=ctx, project_id=project_id, payload=payload)
    return service.serialize_project(db, proj=proj)


@router.post("/projects/{project_id}/reminders/pending", response_model=PendingTaskReminderResponse)
def trigger_pending_task_reminders(
    project_id: uuid.UUID,
    payload: PendingTaskReminderRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> PendingTaskReminderResponse:
    return service.send_pending_task_reminders(db, ctx=ctx, project_id=project_id, payload=payload)


@router.post("/activities/{activity_id}/assign", response_model=WorkOrderActivityResponse)
def assign_activity_to_employee(
    activity_id: uuid.UUID,
    payload: ActivityAssignRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> WorkOrderActivityResponse:
    act = service.assign_activity(db, ctx=ctx, activity_id=activity_id, payload=payload)
    return WorkOrderActivityResponse.model_validate(act)


@router.patch("/activities/{activity_id}/progress", response_model=WorkOrderActivityResponse)
def update_activity_progress(
    activity_id: uuid.UUID,
    payload: ActivityProgressUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkOrderActivityResponse:
    act = service.update_activity_progress(db, ctx=ctx, activity_id=activity_id, payload=payload)
    return WorkOrderActivityResponse.model_validate(act)


@router.post(
    "/activities/{activity_id}/photos",
    response_model=WorkOrderSitePhotoResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_site_photo(
    activity_id: uuid.UUID,
    file: UploadFile = File(...),
    caption: str | None = Form(default=None),
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> WorkOrderSitePhoto:
    raw = await file.read()
    return service.upload_activity_photo(
        db,
        ctx=ctx,
        activity_id=activity_id,
        filename=file.filename or "site.png",
        content_type=file.content_type or "image/png",
        file_bytes=raw,
        caption=caption,
        settings=settings,
    )


@router.get("/photos/{photo_id}")
def get_site_photo(
    photo_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    photo = db.scalar(
        select(WorkOrderSitePhoto).where(
            WorkOrderSitePhoto.id == photo_id,
            WorkOrderSitePhoto.organization_id == ctx.organization_id,
        )
    )
    if photo is None:
        raise NotFoundError("Site photo not found.")
    data = get_storage_client(settings).get_bytes(object_path=photo.storage_path)
    return Response(content=data, media_type=photo.content_type)


@router.post(
    "/projects/{project_id}/measurements",
    response_model=WorkOrderMeasurementResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_measurement_sheet(
    project_id: uuid.UUID,
    payload: MeasurementSheetCreateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> WorkOrderMeasurementSheet:
    return service.create_measurement_sheet(db, ctx=ctx, project_id=project_id, payload=payload)


@router.post("/measurements/{measurement_id}/decision", response_model=WorkOrderMeasurementResponse)
def decide_measurement_sheet(
    measurement_id: uuid.UUID,
    payload: MeasurementDecisionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> WorkOrderMeasurementSheet:
    return service.decide_measurement_sheet(
        db, ctx=ctx, measurement_id=measurement_id, payload=payload
    )


@router.post(
    "/measurements/{measurement_id}/generate-invoice",
    response_model=WorkOrderBillingResponse,
    status_code=status.HTTP_201_CREATED,
)
def generate_draft_sales_invoice(
    measurement_id: uuid.UUID,
    payload: GenerateBillingInvoiceRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> WorkOrderBillingResponse:
    rec = service.generate_draft_sales_invoice(
        db, ctx=ctx, measurement_id=measurement_id, payload=payload
    )
    return WorkOrderBillingResponse.model_validate(rec)


@router.post("/billings/{billing_id}/reviewer-approve", response_model=WorkOrderBillingResponse)
def reviewer_approve_billing(
    billing_id: uuid.UUID,
    payload: BillingDecisionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkOrderBillingResponse:
    rec = service.reviewer_approve_billing(db, ctx=ctx, billing_id=billing_id, payload=payload)
    return WorkOrderBillingResponse.model_validate(rec)


@router.post("/billings/{billing_id}/checker-approve", response_model=WorkOrderBillingResponse)
def checker_approve_billing(
    billing_id: uuid.UUID,
    payload: BillingDecisionRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> WorkOrderBillingResponse:
    effective_key = idempotency_key or f"chk-wo-bill-{billing_id}"
    rec = service.checker_approve_billing(
        db, ctx=ctx, billing_id=billing_id, payload=payload, idempotency_key=effective_key
    )
    return WorkOrderBillingResponse.model_validate(rec)


@router.post("/billings/{billing_id}/reject", response_model=WorkOrderBillingResponse)
def reject_billing_invoice(
    billing_id: uuid.UUID,
    payload: BillingDecisionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkOrderBillingResponse:
    rec = service.reject_billing(db, ctx=ctx, billing_id=billing_id, payload=payload)
    return WorkOrderBillingResponse.model_validate(rec)


@router.post(
    "/billings/{billing_id}/schedule-reminder",
    response_model=WorkOrderReminderScheduleResult,
    status_code=status.HTTP_201_CREATED,
)
def schedule_billing_reminder(
    billing_id: uuid.UUID,
    payload: ScheduleBillingReminderRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> WorkOrderReminderScheduleResult:
    bid, rem = service.schedule_billing_payment_reminder(
        db, ctx=ctx, billing_id=billing_id, payload=payload
    )
    return WorkOrderReminderScheduleResult(
        billing_id=bid, reminder=PaymentReminderResponse.model_validate(rem)
    )
