"""Sequential workflow executor with conditional branches, retries, timeouts, and recovery."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, ForbiddenError
from app.core.idempotency import IdempotencyRecord, compute_request_hash, lookup_idempotent_response
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_log
from app.modules.integrations.models import TallyJobStatus
from app.modules.integrations.tally import service as tally_service
from app.modules.notifications.router import create_notification
from app.modules.workflows.models import (
    WorkflowInstance,
    WorkflowStatus,
    WorkflowTaskExecution,
    WorkflowTaskStatus,
)
from app.modules.workflows.service import _append_history, get_instance_for_org


class TaskExecutionError(Exception):
    """Raised by a task handler when execution fails."""

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


class TaskHandler(Protocol):
    """Protocol implemented by pluggable workflow task handlers."""

    def execute(
        self,
        db: Session,
        *,
        ctx: TenantContext,
        instance: WorkflowInstance,
        task: WorkflowTaskExecution,
    ) -> dict[str, Any]: ...


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def evaluate_condition(expr: dict[str, Any] | None, *, instance: WorkflowInstance) -> bool:
    """Evaluate a deterministic conditional branch expression against workflow data."""
    if not expr:
        return True

    field = str(expr.get("field") or "")
    op = str(expr.get("op") or "==")
    expected = expr.get("value")

    if field == "amount":
        actual: Any = instance.amount
        expected_val: Any = Decimal(str(expected))
    elif field == "resource_type":
        actual = instance.resource_type
        expected_val = str(expected)
    else:
        actual = instance.payload.get(field)
        expected_val = expected

    if op == "==":
        return bool(actual == expected_val)
    if op == "!=":
        return bool(actual != expected_val)
    if op == ">=":
        return actual is not None and bool(actual >= expected_val)
    if op == ">":
        return actual is not None and bool(actual > expected_val)
    if op == "<=":
        return actual is not None and bool(actual <= expected_val)
    if op == "<":
        return actual is not None and bool(actual < expected_val)
    if op == "truthy":
        return bool(actual)
    return False


class DefaultTaskDispatcher:
    """Executes built-in accounting, policy, and Tally Prime posting tasks."""

    def __init__(
        self,
        custom_handlers: dict[str, TaskHandler] | None = None,
    ) -> None:
        self.custom_handlers = custom_handlers or {}

    def run_task(
        self,
        db: Session,
        *,
        ctx: TenantContext,
        instance: WorkflowInstance,
        task: WorkflowTaskExecution,
    ) -> dict[str, Any]:
        if task.task_type in self.custom_handlers:
            return self.custom_handlers[task.task_type].execute(
                db, ctx=ctx, instance=instance, task=task
            )

        if task.task_type == "validate_policy":
            missing = [
                stage
                for stage in instance.required_stages
                if stage not in instance.completed_stages
            ]
            if missing:
                raise ForbiddenError(f"Incomplete approval stages: {', '.join(missing)}.")
            return {"verified_stages": instance.completed_stages}

        if task.task_type == "tally_post":
            if instance.payload.get("simulate_tally_failure"):
                raise TaskExecutionError(str(instance.payload["simulate_tally_failure"]))
            voucher_id_raw = instance.payload.get("tally_voucher_id") or str(instance.resource_id)
            if not instance.approval_request_id:
                raise ForbiddenError("Missing approval_request_id for Tally posting.")
            voucher_id = uuid.UUID(str(voucher_id_raw))
            idem_key = f"wf-{instance.id}-{task.task_key}"
            try:
                job, _ = tally_service.queue_approved_voucher_post(
                    db,
                    ctx=ctx,
                    voucher_id=voucher_id,
                    approval_request_id=instance.approval_request_id,
                    idempotency_key=idem_key,
                )
            except AppError as exc:
                raise TaskExecutionError(exc.message) from exc

            if job.status == TallyJobStatus.FAILED:
                raise TaskExecutionError(job.error_message or "Tally posting failed.")
            return {"tally_sync_job_id": str(job.id), "job_status": job.status.value}

        if task.task_type in ("update_ledger", "notify_stakeholders", "custom_step"):
            if task.task_type == "notify_stakeholders":
                create_notification(
                    db,
                    organization_id=instance.organization_id,
                    recipient_user_id=instance.submitted_by_user_id,
                    event_type="workflow.completed",
                    title=f"Completed: {instance.title}",
                    message="Workflow execution completed successfully.",
                    resource_type="workflow_instance",
                    resource_id=instance.id,
                )
            return {"executed_at": datetime.now(UTC).isoformat(), "task_type": task.task_type}

        raise TaskExecutionError(f"Unsupported workflow task type: {task.task_type}")


def execute_workflow_instance(
    db: Session,
    *,
    ctx: TenantContext,
    instance_id: uuid.UUID,
    idempotency_key: str | None,
    force_run: bool = False,
    dispatcher: DefaultTaskDispatcher | None = None,
) -> tuple[WorkflowInstance, int]:
    """Execute or retry an approved workflow sequentially with idempotency and failure tracking."""
    if not idempotency_key or not idempotency_key.strip():
        raise AppError(
            message="Idempotency-Key header is required to execute a financial workflow.",
            code="IDEMPOTENCY_KEY_REQUIRED",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    clean_key = idempotency_key.strip()
    endpoint = f"/api/v1/workflows/instances/{instance_id}/execute"
    req_hash = compute_request_hash({"instance_id": str(instance_id), "force_run": force_run})

    cached = lookup_idempotent_response(
        db,
        organization_id=ctx.organization_id,
        endpoint=endpoint,
        idempotency_key=clean_key,
        request_hash=req_hash,
    )
    if cached is not None:
        existing = get_instance_for_org(
            db, organization_id=ctx.organization_id, instance_id=instance_id
        )
        return existing, cached.response_status

    instance = get_instance_for_org(
        db, organization_id=ctx.organization_id, instance_id=instance_id
    )

    if instance.status == WorkflowStatus.COMPLETED:
        return instance, status.HTTP_200_OK

    if instance.status == WorkflowStatus.EXECUTION:
        raise ConflictError("Workflow execution is currently in progress.")

    if instance.status not in (WorkflowStatus.APPROVED, WorkflowStatus.FAILED):
        raise ForbiddenError(
            f"Transaction cannot be executed because workflow status is '{instance.status.value}' "
            "and required approval stages are incomplete."
        )

    missing_stages = [st for st in instance.required_stages if st not in instance.completed_stages]
    if missing_stages:
        joined = ", ".join(missing_stages)
        raise ForbiddenError(
            f"Transaction cannot be posted; incomplete approval stage(s): {joined}."
        )

    now = datetime.now(UTC)
    if instance.scheduled_at and _ensure_utc(instance.scheduled_at) > now and not force_run:
        return instance, status.HTTP_202_ACCEPTED

    prev_status = instance.status.value
    instance.status = WorkflowStatus.EXECUTION
    instance.execution_started_at = instance.execution_started_at or now
    instance.idempotency_key = clean_key
    exec_action = (
        "retry_triggered" if prev_status == WorkflowStatus.FAILED.value else "execution_started"
    )
    _append_history(
        db,
        instance=instance,
        stage_name="execution",
        action=exec_action,
        from_status=prev_status,
        to_status=WorkflowStatus.EXECUTION.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        metadata_json={"idempotency_key": clean_key},
    )
    db.commit()

    active_dispatcher = dispatcher or DefaultTaskDispatcher()
    tasks = list(
        db.scalars(
            select(WorkflowTaskExecution)
            .where(
                WorkflowTaskExecution.workflow_instance_id == instance.id,
                WorkflowTaskExecution.organization_id == ctx.organization_id,
            )
            .order_by(WorkflowTaskExecution.sequence_order.asc())
        ).all()
    )

    for task in tasks:
        if task.status in (WorkflowTaskStatus.SUCCEEDED, WorkflowTaskStatus.SKIPPED):
            continue

        if not evaluate_condition(task.condition_expr, instance=instance):
            task.status = WorkflowTaskStatus.SKIPPED
            task.completed_at = datetime.now(UTC)
            db.commit()
            continue

        task_succeeded = False
        max_attempts = 1 + max(0, task.max_retries)
        for _ in range(max_attempts):
            started_at = datetime.now(UTC)
            task.status = WorkflowTaskStatus.RUNNING
            task.attempts += 1
            task.started_at = started_at
            task.heartbeat_at = started_at
            task.error_message = None
            db.commit()

            try:
                output = active_dispatcher.run_task(db, ctx=ctx, instance=instance, task=task)
                elapsed = (datetime.now(UTC) - started_at).total_seconds()
                if elapsed > task.timeout_seconds:
                    raise TaskExecutionError(
                        f"Task '{task.task_key}' exceeded timeout ({task.timeout_seconds}s).",
                        timed_out=True,
                    )
                task.status = WorkflowTaskStatus.SUCCEEDED
                task.output_payload = output
                task.completed_at = datetime.now(UTC)
                db.commit()
                task_succeeded = True
                break
            except TaskExecutionError as exc:
                task.status = (
                    WorkflowTaskStatus.TIMED_OUT if exc.timed_out else WorkflowTaskStatus.FAILED
                )
                task.error_message = str(exc)
                task.completed_at = datetime.now(UTC)
                db.commit()
            except Exception as exc:
                task.status = WorkflowTaskStatus.FAILED
                task.error_message = str(exc)
                task.completed_at = datetime.now(UTC)
                db.commit()

        if not task_succeeded:
            instance.status = WorkflowStatus.FAILED
            _append_history(
                db,
                instance=instance,
                stage_name="execution",
                action="execution_failed",
                from_status=WorkflowStatus.EXECUTION.value,
                to_status=WorkflowStatus.FAILED.value,
                actor_user_id=ctx.user_id,
                actor_role=ctx.role.value,
                reason=task.error_message,
                metadata_json={"failed_task_key": task.task_key, "attempts": task.attempts},
            )
            create_notification(
                db,
                organization_id=instance.organization_id,
                recipient_user_id=instance.submitted_by_user_id,
                event_type="workflow.execution_failed",
                title=f"Execution failed: {instance.title}",
                message=f"Task '{task.task_name}' failed: {task.error_message}",
                resource_type="workflow_instance",
                resource_id=instance.id,
            )
            record_audit_log(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action="workflow_instance.execution_failed",
                resource_type="workflow_instance",
                resource_id=instance.id,
                after_state={"task_key": task.task_key, "error": task.error_message},
            )
            db.commit()
            db.refresh(instance)
            return instance, status.HTTP_200_OK

    instance.status = WorkflowStatus.COMPLETED
    instance.completed_at = datetime.now(UTC)
    _append_history(
        db,
        instance=instance,
        stage_name="completed",
        action="execution_succeeded",
        from_status=WorkflowStatus.EXECUTION.value,
        to_status=WorkflowStatus.COMPLETED.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    db.add(
        IdempotencyRecord(
            organization_id=ctx.organization_id,
            endpoint=endpoint,
            idempotency_key=clean_key,
            request_hash=req_hash,
            response_status=status.HTTP_200_OK,
            response_body={"workflow_instance_id": str(instance.id), "status": "completed"},
        )
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="workflow_instance.completed",
        resource_type="workflow_instance",
        resource_id=instance.id,
        after_state={"status": WorkflowStatus.COMPLETED.value},
    )
    db.commit()
    db.refresh(instance)
    return instance, status.HTTP_200_OK


def recover_interrupted_workflows(
    db: Session,
    *,
    ctx: TenantContext,
) -> list[WorkflowInstance]:
    """Detect interrupted/stale RUNNING tasks past timeout and transition workflows for recovery."""
    now = datetime.now(UTC)
    running_instances = db.scalars(
        select(WorkflowInstance).where(
            WorkflowInstance.organization_id == ctx.organization_id,
            WorkflowInstance.status == WorkflowStatus.EXECUTION,
        )
    ).all()

    recovered: list[WorkflowInstance] = []
    for instance in running_instances:
        running_tasks = db.scalars(
            select(WorkflowTaskExecution).where(
                WorkflowTaskExecution.workflow_instance_id == instance.id,
                WorkflowTaskExecution.status == WorkflowTaskStatus.RUNNING,
            )
        ).all()
        interrupted_any = False
        for task in running_tasks:
            ref_time = _ensure_utc(task.heartbeat_at or task.started_at or now)
            if now > ref_time + timedelta(seconds=task.timeout_seconds):
                task.status = WorkflowTaskStatus.INTERRUPTED
                task.error_message = "Task execution interrupted past timeout; eligible for retry."
                task.completed_at = now
                interrupted_any = True
        if interrupted_any or not running_tasks:
            instance.status = WorkflowStatus.FAILED
            _append_history(
                db,
                instance=instance,
                stage_name="execution",
                action="execution_interrupted_recovered",
                from_status=WorkflowStatus.EXECUTION.value,
                to_status=WorkflowStatus.FAILED.value,
                actor_user_id=ctx.user_id,
                actor_role=ctx.role.value,
                reason="Interrupted execution detected and transitioned to failed for safe retry.",
            )
            recovered.append(instance)

    db.commit()
    return recovered


def run_due_scheduled_workflows(
    db: Session,
    *,
    ctx: TenantContext,
    dispatcher: DefaultTaskDispatcher | None = None,
) -> list[WorkflowInstance]:
    """Execute approved workflows whose scheduled_at timestamp has arrived."""
    now = datetime.now(UTC)
    candidates = db.scalars(
        select(WorkflowInstance).where(
            WorkflowInstance.organization_id == ctx.organization_id,
            WorkflowInstance.status == WorkflowStatus.APPROVED,
            WorkflowInstance.scheduled_at.is_not(None),
        )
    ).all()

    executed: list[WorkflowInstance] = []
    for inst in candidates:
        if inst.scheduled_at and _ensure_utc(inst.scheduled_at) <= now:
            updated, _ = execute_workflow_instance(
                db,
                ctx=ctx,
                instance_id=inst.id,
                idempotency_key=f"sched-{inst.id}-{int(now.timestamp())}",
                force_run=True,
                dispatcher=dispatcher,
            )
            executed.append(updated)
    return executed
