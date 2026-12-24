"""FastAPI router for GST datasets, 6-category reconciliation, ITC, notices, rules, & reports."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import Permission, TenantContext, require_permission
from app.modules.gst import service as gst_service
from app.modules.gst.models import (
    GstCheckCategory,
    GstDatasetSource,
    GstDiscrepancyType,
    GstNoticeRecord,
    GstReconciliationItem,
    GstReconciliationRun,
)
from app.modules.gst.schemas import (
    GstAccuracyReportResponse,
    GstApiFetchRequest,
    GstDashboardResponse,
    GstDatasetIngestRequest,
    GstNoticeResponse,
    GstReconItemResponse,
    GstReconRunResponse,
    GstReturnRecordResponse,
    GstReviewRequest,
    GstRuleCreate,
    GstRuleResponse,
    GstRunExecuteRequest,
)
from app.modules.gst.service import GstApiProvider, UnconfiguredGstApiProvider

router = APIRouter(prefix="/gst", tags=["gst"])


def get_gst_api_provider() -> GstApiProvider:
    return UnconfiguredGstApiProvider()


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "gst",
        "status": "active",
        "description": "Multi-return GST reconciliation, ITC eligibility, and notice management.",
    }


@router.get("/rules", response_model=list[GstRuleResponse])
def list_gst_rules(
    active_only: bool = False,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[GstRuleResponse]:
    return [
        GstRuleResponse.model_validate(r)
        for r in gst_service.list_gst_rules(db, ctx=ctx, active_only=active_only)
    ]


@router.post("/rules", response_model=GstRuleResponse, status_code=status.HTTP_201_CREATED)
def publish_gst_rule(
    payload: GstRuleCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> GstRuleResponse:
    rule = gst_service.publish_gst_rule_version(db, ctx=ctx, payload=payload)
    return GstRuleResponse.model_validate(rule)


@router.post(
    "/datasets/ingest",
    response_model=list[GstReturnRecordResponse],
    status_code=status.HTTP_201_CREATED,
)
def ingest_gst_dataset_json(
    payload: GstDatasetIngestRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[GstReturnRecordResponse]:
    rows = gst_service.ingest_dataset_rows(
        db,
        ctx=ctx,
        source_type=payload.source_type,
        return_period=payload.return_period,
        rows=payload.records,
        ingestion_method="json_upload",
        replace_period_source=payload.replace_period_source,
    )
    return [GstReturnRecordResponse.model_validate(r) for r in rows]


@router.post(
    "/datasets/upload",
    response_model=list[GstReturnRecordResponse],
    status_code=status.HTTP_201_CREATED,
)
def upload_gst_dataset_file(
    source_type: GstDatasetSource = Form(...),
    return_period: str = Form(...),
    replace_period_source: bool = Form(False),
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[GstReturnRecordResponse]:
    content = file.file.read()
    rows = gst_service.ingest_dataset_file(
        db,
        ctx=ctx,
        source_type=source_type,
        return_period=return_period,
        filename=file.filename or "dataset.json",
        file_bytes=content,
        replace_period_source=replace_period_source,
    )
    return [GstReturnRecordResponse.model_validate(r) for r in rows]


@router.post("/datasets/api-fetch")
def fetch_gst_dataset_via_api(
    payload: GstApiFetchRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    provider: GstApiProvider = Depends(get_gst_api_provider),
) -> dict[str, int]:
    return gst_service.fetch_via_authorized_api(
        db,
        ctx=ctx,
        provider=provider,
        return_period=payload.return_period,
        gstin=payload.gstin,
        sources=payload.sources,
    )


@router.post(
    "/reconcile",
    response_model=GstReconRunResponse,
    status_code=status.HTTP_201_CREATED,
)
def execute_gst_reconciliation(
    payload: GstRunExecuteRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> GstReconRunResponse:
    run = gst_service.run_gst_reconciliation(db, ctx=ctx, payload=payload)
    return GstReconRunResponse.model_validate(run)


@router.get("/dashboard", response_model=GstDashboardResponse)
def get_gst_dashboard(
    return_period: str | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> GstDashboardResponse:
    return gst_service.build_gst_dashboard(db, ctx=ctx, return_period=return_period)


@router.get("/runs", response_model=list[GstReconRunResponse])
def list_gst_runs(
    return_period: str | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[GstReconRunResponse]:
    stmt = select(GstReconciliationRun).where(
        GstReconciliationRun.organization_id == ctx.organization_id
    )
    if return_period:
        stmt = stmt.where(GstReconciliationRun.return_period == return_period)
    rows = db.scalars(stmt.order_by(GstReconciliationRun.created_at.desc())).all()
    return [GstReconRunResponse.model_validate(r) for r in rows]


@router.get("/runs/{run_id}/items", response_model=list[GstReconItemResponse])
def list_gst_run_items(
    run_id: uuid.UUID,
    check_category: GstCheckCategory | None = None,
    discrepancy_type: GstDiscrepancyType | None = None,
    exceptions_only: bool = False,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[GstReconItemResponse]:
    stmt = select(GstReconciliationItem).where(
        GstReconciliationItem.run_id == run_id,
        GstReconciliationItem.organization_id == ctx.organization_id,
    )
    if check_category is not None:
        stmt = stmt.where(GstReconciliationItem.check_category == check_category)
    if discrepancy_type is not None:
        stmt = stmt.where(GstReconciliationItem.discrepancy_type == discrepancy_type)
    if exceptions_only:
        stmt = stmt.where(GstReconciliationItem.discrepancy_type != GstDiscrepancyType.MATCHED)
    rows = db.scalars(
        stmt.order_by(
            GstReconciliationItem.check_category.asc(), GstReconciliationItem.invoice_number.asc()
        )
    ).all()
    return [GstReconItemResponse.model_validate(i) for i in rows]


@router.get("/runs/{run_id}/accuracy-report", response_model=GstAccuracyReportResponse)
def get_gst_accuracy_report(
    run_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> GstAccuracyReportResponse:
    return gst_service.build_accuracy_report(db, ctx=ctx, run_id=run_id)


@router.get("/runs/{run_id}/export")
def export_gst_run_report(
    run_id: uuid.UUID,
    format: str = "xlsx",  # noqa: A002
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> Response:
    content, media_type, fname = gst_service.export_gst_report_bytes(
        db, ctx=ctx, run_id=run_id, file_format=format
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.post("/runs/{run_id}/review", response_model=GstReconRunResponse)
def review_gst_run(
    run_id: uuid.UUID,
    payload: GstReviewRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> GstReconRunResponse:
    run = gst_service.review_recon_run(db, ctx=ctx, run_id=run_id, payload=payload)
    return GstReconRunResponse.model_validate(run)


@router.post("/items/{item_id}/review", response_model=GstReconItemResponse)
def review_gst_item(
    item_id: uuid.UUID,
    payload: GstReviewRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> GstReconItemResponse:
    item = gst_service.review_recon_item(db, ctx=ctx, item_id=item_id, payload=payload)
    return GstReconItemResponse.model_validate(item)


@router.post(
    "/notices/upload",
    response_model=GstNoticeResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_gst_notice(
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> GstNoticeResponse:
    notice = gst_service.upload_gst_notice(
        db,
        ctx=ctx,
        filename=file.filename or "notice.pdf",
        file_bytes=file.file.read(),
    )
    return GstNoticeResponse.model_validate(notice)


@router.get("/notices", response_model=list[GstNoticeResponse])
def list_gst_notices(
    ctx: TenantContext = Depends(require_permission(Permission.REPORTS_VIEW)),
    db: Session = Depends(get_db),
) -> list[GstNoticeResponse]:
    rows = db.scalars(
        select(GstNoticeRecord)
        .where(GstNoticeRecord.organization_id == ctx.organization_id)
        .order_by(GstNoticeRecord.response_due_date.asc())
    ).all()
    return [GstNoticeResponse.model_validate(n) for n in rows]


@router.post("/notices/{notice_id}/review", response_model=GstNoticeResponse)
def review_gst_notice(
    notice_id: uuid.UUID,
    payload: GstReviewRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> GstNoticeResponse:
    notice = gst_service.review_gst_notice(db, ctx=ctx, notice_id=notice_id, payload=payload)
    return GstNoticeResponse.model_validate(notice)
