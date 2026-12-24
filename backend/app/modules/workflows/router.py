"""Workflow definitions, instances, sequential execution, recovery, and scheduling API."""

import uuid

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    Permission,
    TenantContext,
    get_current_tenant_context,
    require_permission,
)
from app.modules.workflows import executor, service
from app.modules.workflows.executor import DefaultTaskDispatcher
from app.modules.workflows.models import WorkflowDefinition, WorkflowInstance, WorkflowStatus
from app.modules.workflows.schemas import (
    WorkflowDefinitionCreate,
    WorkflowDefinitionResponse,
    WorkflowExecuteRequest,
    WorkflowInstanceCreate,
    WorkflowInstanceResponse,
    WorkflowSubmitRequest,
)

router = APIRouter(prefix="/workflows", tags=["workflows"])


def get_task_dispatcher() -> DefaultTaskDispatcher:
    return DefaultTaskDispatcher()


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "workflows",
        "status": "active",
        "description": "Reusable sequential workflow execution, retries, and scheduling engine.",
    }


@router.get("/definitions", response_model=list[WorkflowDefinitionResponse])
def list_definitions(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkflowDefinition]:
    return service.list_workflow_definitions(db, ctx=ctx)


@router.post(
    "/definitions",
    response_model=WorkflowDefinitionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_definition(
    payload: WorkflowDefinitionCreate,
    ctx: TenantContext = Depends(require_permission(Permission.ORGANIZATION_SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> WorkflowDefinition:
    return service.create_workflow_definition(db, ctx=ctx, payload=payload)


@router.get("/instances", response_model=list[WorkflowInstanceResponse])
def list_instances(
    status_filter: WorkflowStatus | None = None,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkflowInstanceResponse]:
    stmt = select(WorkflowInstance).where(WorkflowInstance.organization_id == ctx.organization_id)
    if status_filter is not None:
        stmt = stmt.where(WorkflowInstance.status == status_filter)
    rows = db.scalars(stmt.order_by(WorkflowInstance.created_at.desc())).all()
    return [service.serialize_instance(db, instance=row) for row in rows]


@router.post(
    "/instances",
    response_model=WorkflowInstanceResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_instance(
    payload: WorkflowInstanceCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.create_workflow_instance(db, ctx=ctx, payload=payload)
    return service.serialize_instance(db, instance=instance)


@router.get("/instances/{instance_id}", response_model=WorkflowInstanceResponse)
def get_instance(
    instance_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.get_instance_for_org(
        db, organization_id=ctx.organization_id, instance_id=instance_id
    )
    return service.serialize_instance(db, instance=instance)


@router.post("/instances/{instance_id}/submit", response_model=WorkflowInstanceResponse)
def submit_instance(
    instance_id: uuid.UUID,
    payload: WorkflowSubmitRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.submit_or_resubmit_instance(
        db, ctx=ctx, instance_id=instance_id, payload=payload
    )
    return service.serialize_instance(db, instance=instance)


@router.post("/instances/{instance_id}/execute", response_model=WorkflowInstanceResponse)
def execute_instance(
    instance_id: uuid.UUID,
    response: Response,
    payload: WorkflowExecuteRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.VOUCHERS_POST)),
    db: Session = Depends(get_db),
    dispatcher: DefaultTaskDispatcher = Depends(get_task_dispatcher),
) -> WorkflowInstanceResponse:
    instance, code = executor.execute_workflow_instance(
        db,
        ctx=ctx,
        instance_id=instance_id,
        idempotency_key=idempotency_key,
        force_run=payload.force_run if payload else False,
        dispatcher=dispatcher,
    )
    response.status_code = code
    return service.serialize_instance(db, instance=instance)


@router.post("/instances/{instance_id}/retry", response_model=WorkflowInstanceResponse)
def retry_failed_instance(
    instance_id: uuid.UUID,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.VOUCHERS_POST)),
    db: Session = Depends(get_db),
    dispatcher: DefaultTaskDispatcher = Depends(get_task_dispatcher),
) -> WorkflowInstanceResponse:
    instance, code = executor.execute_workflow_instance(
        db,
        ctx=ctx,
        instance_id=instance_id,
        idempotency_key=idempotency_key,
        force_run=True,
        dispatcher=dispatcher,
    )
    response.status_code = code
    return service.serialize_instance(db, instance=instance)


@router.post("/instances/{instance_id}/cancel", response_model=WorkflowInstanceResponse)
def cancel_instance(
    instance_id: uuid.UUID,
    reason: str | None = None,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> WorkflowInstanceResponse:
    instance = service.cancel_workflow_instance(db, ctx=ctx, instance_id=instance_id, reason=reason)
    return service.serialize_instance(db, instance=instance)


@router.post("/recover-interrupted", response_model=list[WorkflowInstanceResponse])
def recover_interrupted(
    ctx: TenantContext = Depends(require_permission(Permission.VOUCHERS_POST)),
    db: Session = Depends(get_db),
) -> list[WorkflowInstanceResponse]:
    recovered = executor.recover_interrupted_workflows(db, ctx=ctx)
    return [service.serialize_instance(db, instance=inst) for inst in recovered]


@router.post("/run-scheduled", response_model=list[WorkflowInstanceResponse])
def run_scheduled(
    ctx: TenantContext = Depends(require_permission(Permission.VOUCHERS_POST)),
    db: Session = Depends(get_db),
    dispatcher: DefaultTaskDispatcher = Depends(get_task_dispatcher),
) -> list[WorkflowInstanceResponse]:
    executed = executor.run_due_scheduled_workflows(db, ctx=ctx, dispatcher=dispatcher)
    return [service.serialize_instance(db, instance=inst) for inst in executed]
