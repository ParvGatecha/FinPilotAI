"""Human approval queue, history, rejection, correction, and resubmission API."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import TenantContext, get_current_tenant_context
from app.modules.workflows import service
from app.modules.workflows.models import (
    ApprovalHistoryEvent,
    WorkflowInstance,
    WorkflowStatus,
)
from app.modules.workflows.schemas import (
    ApprovalHistoryEventResponse,
    WorkflowDecisionRequest,
    WorkflowInstanceResponse,
    WorkflowRejectRequest,
    WorkflowSubmitRequest,
)

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "approvals",
        "status": "active",
        "description": "Human-in-the-loop approval queues, safeguards, and immutable history.",
    }


@router.get("/pending", response_model=list[WorkflowInstanceResponse])
def list_pending_approvals(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkflowInstanceResponse]:
    rows = db.scalars(
        select(WorkflowInstance)
        .where(
            WorkflowInstance.organization_id == ctx.organization_id,
            WorkflowInstance.status.in_(
                [
                    WorkflowStatus.SUBMITTED,
                    WorkflowStatus.REVIEWER_APPROVAL,
                    WorkflowStatus.CHECKER_APPROVAL,
                ]
            ),
        )
        .order_by(WorkflowInstance.created_at.desc())
    ).all()
    return [service.serialize_instance(db, instance=row) for row in rows]


@router.get("/my-submissions", response_model=list[WorkflowInstanceResponse])
def list_my_submissions(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkflowInstanceResponse]:
    rows = db.scalars(
        select(WorkflowInstance)
        .where(
            WorkflowInstance.organization_id == ctx.organization_id,
            WorkflowInstance.submitted_by_user_id == ctx.user_id,
        )
        .order_by(WorkflowInstance.created_at.desc())
    ).all()
    return [service.serialize_instance(db, instance=row) for row in rows]


@router.get("/rejected", response_model=list[WorkflowInstanceResponse])
def list_rejected_transactions(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkflowInstanceResponse]:
    rows = db.scalars(
        select(WorkflowInstance)
        .where(
            WorkflowInstance.organization_id == ctx.organization_id,
            WorkflowInstance.status.in_(
                [WorkflowStatus.REJECTED, WorkflowStatus.REQUIRES_CORRECTION]
            ),
        )
        .order_by(WorkflowInstance.updated_at.desc())
    ).all()
    return [service.serialize_instance(db, instance=row) for row in rows]


@router.get("/execution-failures", response_model=list[WorkflowInstanceResponse])
def list_execution_failures(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkflowInstanceResponse]:
    rows = db.scalars(
        select(WorkflowInstance)
        .where(
            WorkflowInstance.organization_id == ctx.organization_id,
            WorkflowInstance.status == WorkflowStatus.FAILED,
        )
        .order_by(WorkflowInstance.updated_at.desc())
    ).all()
    return [service.serialize_instance(db, instance=row) for row in rows]


@router.get("/history", response_model=list[ApprovalHistoryEventResponse])
def list_approval_history(
    workflow_instance_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[ApprovalHistoryEvent]:
    stmt = select(ApprovalHistoryEvent).where(
        ApprovalHistoryEvent.organization_id == ctx.organization_id
    )
    if workflow_instance_id is not None:
        stmt = stmt.where(ApprovalHistoryEvent.workflow_instance_id == workflow_instance_id)
    return list(db.scalars(stmt.order_by(ApprovalHistoryEvent.created_at.desc()).limit(250)).all())


@router.post("/{instance_id}/approve", response_model=WorkflowInstanceResponse)
def approve_stage(
    instance_id: uuid.UUID,
    payload: WorkflowDecisionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.approve_workflow_stage(db, ctx=ctx, instance_id=instance_id, payload=payload)
    return service.serialize_instance(db, instance=instance)


@router.post("/{instance_id}/reject", response_model=WorkflowInstanceResponse)
def reject_transaction(
    instance_id: uuid.UUID,
    payload: WorkflowRejectRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.reject_or_request_correction(
        db, ctx=ctx, instance_id=instance_id, payload=payload, require_correction=False
    )
    return service.serialize_instance(db, instance=instance)


@router.post("/{instance_id}/request-correction", response_model=WorkflowInstanceResponse)
def request_correction(
    instance_id: uuid.UUID,
    payload: WorkflowRejectRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.reject_or_request_correction(
        db, ctx=ctx, instance_id=instance_id, payload=payload, require_correction=True
    )
    return service.serialize_instance(db, instance=instance)


@router.post("/{instance_id}/resubmit", response_model=WorkflowInstanceResponse)
def resubmit_transaction(
    instance_id: uuid.UUID,
    payload: WorkflowSubmitRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.submit_or_resubmit_instance(
        db, ctx=ctx, instance_id=instance_id, payload=payload
    )
    return service.serialize_instance(db, instance=instance)
