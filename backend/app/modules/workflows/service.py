"""Workflow definition, approval state machine, financial safeguards, and immutable history."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.core.financial import round_money
from app.core.security import Permission, Role, TenantContext
from app.modules.approvals.models import ApprovalRequest, ApprovalStatus
from app.modules.audit.service import record_audit_log
from app.modules.notifications.router import create_notification
from app.modules.organizations.service import verify_company_in_org
from app.modules.users.models import OrganizationMember
from app.modules.workflows.models import (
    ApprovalHistoryEvent,
    WorkflowDefinition,
    WorkflowInstance,
    WorkflowStatus,
    WorkflowTaskExecution,
    WorkflowTaskStatus,
)
from app.modules.workflows.schemas import (
    ApprovalHistoryEventResponse,
    WorkflowDecisionRequest,
    WorkflowDefinitionCreate,
    WorkflowInstanceCreate,
    WorkflowInstanceResponse,
    WorkflowRejectRequest,
    WorkflowSubmitRequest,
    WorkflowTaskExecutionResponse,
)

REVIEWER_CAPABLE_ROLES: frozenset[Role] = frozenset(
    {
        Role.REVIEWER,
        Role.CHECKER,
        Role.ADMINISTRATOR,
        Role.ORGANIZATION_OWNER,
        Role.SUPER_ADMIN,
    }
)


def _append_history(
    db: Session,
    *,
    instance: WorkflowInstance,
    stage_name: str,
    action: str,
    from_status: str | None,
    to_status: str,
    actor_user_id: uuid.UUID | None,
    actor_role: str | None,
    comment: str | None = None,
    reason: str | None = None,
    metadata_json: dict[str, Any] | None = None,
) -> ApprovalHistoryEvent:
    entry = ApprovalHistoryEvent(
        organization_id=instance.organization_id,
        workflow_instance_id=instance.id,
        stage_name=stage_name,
        action=action,
        from_status=from_status,
        to_status=to_status,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        comment=comment,
        reason=reason,
        metadata_json=metadata_json,
    )
    db.add(entry)
    return entry


def _verify_org_member(
    db: Session, *, organization_id: uuid.UUID, user_id: uuid.UUID, label: str
) -> None:
    member = db.scalar(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == user_id,
            OrganizationMember.is_active.is_(True),
        )
    )
    if member is None:
        raise NotFoundError(f"Assigned {label} is not an active member of this organization.")


def create_workflow_definition(
    db: Session,
    *,
    ctx: TenantContext,
    payload: WorkflowDefinitionCreate,
) -> WorkflowDefinition:
    code = payload.code.strip().lower()
    if (
        db.scalar(
            select(WorkflowDefinition.id).where(
                WorkflowDefinition.organization_id == ctx.organization_id,
                WorkflowDefinition.code == code,
            )
        )
        is not None
    ):
        raise ConflictError(f"Workflow definition code '{code}' already exists.")

    tasks_json = (
        [t.model_dump(mode="json") for t in payload.tasks_template]
        if payload.tasks_template
        else [
            {
                "task_key": "validate_policy",
                "task_name": "Validate Approval Policy",
                "task_type": "validate_policy",
                "sequence_order": 1,
                "max_retries": 0,
                "timeout_seconds": 15,
            },
            {
                "task_key": "finalize_posting",
                "task_name": "Finalize Financial Posting",
                "task_type": "update_ledger",
                "sequence_order": 2,
                "max_retries": 2,
                "timeout_seconds": 30,
            },
        ]
    )

    definition = WorkflowDefinition(
        organization_id=ctx.organization_id,
        name=payload.name.strip(),
        code=code,
        resource_type=payload.resource_type.strip(),
        require_reviewer=payload.require_reviewer,
        require_checker=payload.require_checker,
        allow_self_approval=payload.allow_self_approval,
        amount_threshold_for_checker=round_money(payload.amount_threshold_for_checker),
        tasks_template=tasks_json,
    )
    db.add(definition)
    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="workflow_definition.created",
        resource_type="workflow_definition",
        resource_id=definition.id,
        after_state={"code": code, "require_reviewer": definition.require_reviewer},
    )
    db.commit()
    db.refresh(definition)
    return definition


def list_workflow_definitions(db: Session, *, ctx: TenantContext) -> list[WorkflowDefinition]:
    return list(
        db.scalars(
            select(WorkflowDefinition)
            .where(WorkflowDefinition.organization_id == ctx.organization_id)
            .order_by(WorkflowDefinition.created_at.desc())
        ).all()
    )


def _resolve_required_stages(definition: WorkflowDefinition, amount: Decimal) -> list[str]:
    stages: list[str] = []
    if definition.require_reviewer:
        stages.append(WorkflowStatus.REVIEWER_APPROVAL.value)
    if definition.require_checker and amount >= definition.amount_threshold_for_checker:
        stages.append(WorkflowStatus.CHECKER_APPROVAL.value)
    return stages


def _sync_approval_request(
    db: Session,
    *,
    instance: WorkflowInstance,
    status: ApprovalStatus,
    actor_user_id: uuid.UUID,
    notes: str | None = None,
) -> None:
    if instance.approval_request_id is None:
        return
    req = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == instance.approval_request_id,
            ApprovalRequest.organization_id == instance.organization_id,
        )
    )
    if req is None:
        return
    req.status = status
    if status != ApprovalStatus.PENDING:
        req.reviewed_by_user_id = actor_user_id
        req.reviewed_at = datetime.now(UTC)
    if notes:
        req.notes = notes


def _populate_instance_tasks(
    db: Session, *, instance: WorkflowInstance, definition: WorkflowDefinition
) -> None:
    existing = db.scalars(
        select(WorkflowTaskExecution).where(
            WorkflowTaskExecution.workflow_instance_id == instance.id
        )
    ).all()
    if existing:
        return
    for spec in sorted(definition.tasks_template, key=lambda x: int(x.get("sequence_order", 1))):
        db.add(
            WorkflowTaskExecution(
                organization_id=instance.organization_id,
                workflow_instance_id=instance.id,
                task_key=str(spec["task_key"]),
                task_name=str(spec["task_name"]),
                task_type=str(spec["task_type"]),
                sequence_order=int(spec.get("sequence_order", 1)),
                condition_expr=spec.get("condition_expr"),
                status=WorkflowTaskStatus.PENDING,
                max_retries=int(spec.get("max_retries", 2)),
                timeout_seconds=int(spec.get("timeout_seconds", 30)),
                input_payload=dict(instance.payload),
            )
        )


def _apply_submission_transition(
    db: Session,
    *,
    instance: WorkflowInstance,
    definition: WorkflowDefinition,
    ctx: TenantContext,
    action_name: str,
    comment: str | None,
) -> None:
    prev_status = instance.status.value
    required_stages = _resolve_required_stages(definition, instance.amount)
    instance.required_stages = required_stages
    instance.completed_stages = []
    instance.submission_count += 1
    instance.rejection_reason = None

    instance.status = WorkflowStatus.SUBMITTED
    _append_history(
        db,
        instance=instance,
        stage_name="submitted",
        action=action_name,
        from_status=prev_status,
        to_status=WorkflowStatus.SUBMITTED.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        comment=comment,
    )

    if not required_stages:
        instance.status = WorkflowStatus.APPROVED
        _sync_approval_request(
            db, instance=instance, status=ApprovalStatus.APPROVED, actor_user_id=ctx.user_id
        )
        _append_history(
            db,
            instance=instance,
            stage_name="approved",
            action="auto_approved",
            from_status=WorkflowStatus.SUBMITTED.value,
            to_status=WorkflowStatus.APPROVED.value,
            actor_user_id=ctx.user_id,
            actor_role=ctx.role.value,
            comment="No approval stages configured.",
        )
        return

    next_stage = WorkflowStatus(required_stages[0])
    instance.status = next_stage
    _sync_approval_request(
        db, instance=instance, status=ApprovalStatus.PENDING, actor_user_id=ctx.user_id
    )
    _append_history(
        db,
        instance=instance,
        stage_name=next_stage.value,
        action="routed_for_approval",
        from_status=WorkflowStatus.SUBMITTED.value,
        to_status=next_stage.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )

    recipient = (
        instance.assigned_reviewer_id
        if next_stage == WorkflowStatus.REVIEWER_APPROVAL
        else instance.assigned_checker_id
    )
    if recipient:
        create_notification(
            db,
            organization_id=instance.organization_id,
            recipient_user_id=recipient,
            event_type="approval.requested",
            title=f"Approval required: {instance.title}",
            message=(
                f"Transaction ({instance.amount} {instance.currency}) requires {next_stage.value}."
            ),
            resource_type="workflow_instance",
            resource_id=instance.id,
        )


def create_workflow_instance(
    db: Session,
    *,
    ctx: TenantContext,
    payload: WorkflowInstanceCreate,
) -> WorkflowInstance:
    definition = db.scalar(
        select(WorkflowDefinition).where(
            WorkflowDefinition.id == payload.definition_id,
            WorkflowDefinition.organization_id == ctx.organization_id,
            WorkflowDefinition.is_active.is_(True),
        )
    )
    if definition is None:
        raise NotFoundError("Active workflow definition not found in this organization.")

    if payload.assigned_reviewer_id:
        _verify_org_member(
            db,
            organization_id=ctx.organization_id,
            user_id=payload.assigned_reviewer_id,
            label="reviewer",
        )
    if payload.assigned_checker_id:
        _verify_org_member(
            db,
            organization_id=ctx.organization_id,
            user_id=payload.assigned_checker_id,
            label="checker",
        )

    res_id = payload.resource_id or uuid.uuid4()
    amount = round_money(payload.amount)

    approval_req = ApprovalRequest(
        organization_id=ctx.organization_id,
        resource_type=payload.resource_type.strip(),
        resource_id=res_id,
        status=ApprovalStatus.PENDING,
        requested_by_user_id=ctx.user_id,
        amount=amount,
        currency=payload.currency.upper(),
        notes=payload.title.strip(),
    )
    db.add(approval_req)
    db.flush()

    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=payload.company_id
    )
    instance = WorkflowInstance(
        organization_id=ctx.organization_id,
        definition_id=definition.id,
        company_id=validated_company_id,
        resource_type=payload.resource_type.strip(),
        resource_id=res_id,
        title=payload.title.strip(),
        amount=amount,
        currency=payload.currency.upper(),
        status=WorkflowStatus.DRAFT,
        required_stages=_resolve_required_stages(definition, amount),
        completed_stages=[],
        submitted_by_user_id=ctx.user_id,
        assigned_reviewer_id=payload.assigned_reviewer_id,
        assigned_checker_id=payload.assigned_checker_id,
        approval_request_id=approval_req.id,
        payload=payload.payload,
        scheduled_at=payload.scheduled_at,
    )
    db.add(instance)
    db.flush()

    _populate_instance_tasks(db, instance=instance, definition=definition)
    _append_history(
        db,
        instance=instance,
        stage_name="draft",
        action="created",
        from_status=None,
        to_status=WorkflowStatus.DRAFT.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )

    if payload.submit_immediately:
        _apply_submission_transition(
            db,
            instance=instance,
            definition=definition,
            ctx=ctx,
            action_name="submitted",
            comment="Submitted on creation",
        )

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="workflow_instance.created",
        resource_type="workflow_instance",
        resource_id=instance.id,
        after_state={"status": instance.status.value, "amount": str(instance.amount)},
    )
    db.commit()
    db.refresh(instance)
    return instance


def get_instance_for_org(
    db: Session, *, organization_id: uuid.UUID, instance_id: uuid.UUID
) -> WorkflowInstance:
    instance = db.scalar(
        select(WorkflowInstance).where(
            WorkflowInstance.id == instance_id,
            WorkflowInstance.organization_id == organization_id,
        )
    )
    if instance is None:
        raise NotFoundError("Workflow instance not found in this organization.")
    return instance


def serialize_instance(db: Session, *, instance: WorkflowInstance) -> WorkflowInstanceResponse:
    history = list(
        db.scalars(
            select(ApprovalHistoryEvent)
            .where(
                ApprovalHistoryEvent.workflow_instance_id == instance.id,
                ApprovalHistoryEvent.organization_id == instance.organization_id,
            )
            .order_by(ApprovalHistoryEvent.created_at.asc())
        ).all()
    )
    tasks = list(
        db.scalars(
            select(WorkflowTaskExecution)
            .where(
                WorkflowTaskExecution.workflow_instance_id == instance.id,
                WorkflowTaskExecution.organization_id == instance.organization_id,
            )
            .order_by(WorkflowTaskExecution.sequence_order.asc())
        ).all()
    )
    resp = WorkflowInstanceResponse.model_validate(instance)
    resp.history = [ApprovalHistoryEventResponse.model_validate(h) for h in history]
    resp.tasks = [WorkflowTaskExecutionResponse.model_validate(t) for t in tasks]
    return resp


def submit_or_resubmit_instance(
    db: Session,
    *,
    ctx: TenantContext,
    instance_id: uuid.UUID,
    payload: WorkflowSubmitRequest,
) -> WorkflowInstance:
    instance = get_instance_for_org(
        db, organization_id=ctx.organization_id, instance_id=instance_id
    )
    if instance.status not in (
        WorkflowStatus.DRAFT,
        WorkflowStatus.REQUIRES_CORRECTION,
        WorkflowStatus.REJECTED,
    ):
        raise ConflictError(f"Cannot submit workflow from status '{instance.status.value}'.")

    definition = db.scalar(
        select(WorkflowDefinition).where(WorkflowDefinition.id == instance.definition_id)
    )
    if definition is None:
        raise NotFoundError("Workflow definition not found.")

    if payload.assigned_reviewer_id:
        _verify_org_member(
            db,
            organization_id=ctx.organization_id,
            user_id=payload.assigned_reviewer_id,
            label="reviewer",
        )
        instance.assigned_reviewer_id = payload.assigned_reviewer_id
    if payload.assigned_checker_id:
        _verify_org_member(
            db,
            organization_id=ctx.organization_id,
            user_id=payload.assigned_checker_id,
            label="checker",
        )
        instance.assigned_checker_id = payload.assigned_checker_id
    if payload.payload is not None:
        instance.payload = payload.payload

    action_name = "submitted" if instance.status == WorkflowStatus.DRAFT else "resubmitted"
    _apply_submission_transition(
        db,
        instance=instance,
        definition=definition,
        ctx=ctx,
        action_name=action_name,
        comment=payload.comment,
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action=f"workflow_instance.{action_name}",
        resource_type="workflow_instance",
        resource_id=instance.id,
        after_state={
            "status": instance.status.value,
            "submission_count": instance.submission_count,
        },
    )
    db.commit()
    db.refresh(instance)
    return instance


def _enforce_approver_safeguards(
    db: Session,
    *,
    instance: WorkflowInstance,
    ctx: TenantContext,
    stage: WorkflowStatus,
) -> None:
    definition = db.scalar(
        select(WorkflowDefinition).where(WorkflowDefinition.id == instance.definition_id)
    )
    if definition is None:
        raise NotFoundError("Workflow definition not found.")

    cfg = get_settings()
    dev_self_approval = cfg.environment == "development" and cfg.allow_dev_self_approval
    if (
        not dev_self_approval
        and not definition.allow_self_approval
        and ctx.user_id == instance.submitted_by_user_id
    ):
        raise ForbiddenError("Self-approval is prohibited by organizational policy.")

    if stage == WorkflowStatus.REVIEWER_APPROVAL:
        if (
            ctx.role not in REVIEWER_CAPABLE_ROLES
            and Permission.INVOICES_APPROVE not in ctx.permissions
        ):
            raise ForbiddenError("Role is not authorized to perform Reviewer approval.")
        if (
            instance.assigned_reviewer_id is not None
            and ctx.user_id != instance.assigned_reviewer_id
            and ctx.role not in (Role.ORGANIZATION_OWNER, Role.SUPER_ADMIN)
        ):
            raise ForbiddenError("Only the assigned reviewer can act on this workflow.")
    elif stage == WorkflowStatus.CHECKER_APPROVAL:
        if (
            Permission.INVOICES_APPROVE not in ctx.permissions
            and Permission.VOUCHERS_POST not in ctx.permissions
        ):
            raise ForbiddenError("Role is not authorized to perform Checker approval.")
        if (
            instance.assigned_checker_id is not None
            and ctx.user_id != instance.assigned_checker_id
            and ctx.role not in (Role.ORGANIZATION_OWNER, Role.SUPER_ADMIN)
        ):
            raise ForbiddenError("Only the assigned checker can act on this workflow.")


def approve_workflow_stage(
    db: Session,
    *,
    ctx: TenantContext,
    instance_id: uuid.UUID,
    payload: WorkflowDecisionRequest,
) -> WorkflowInstance:
    instance = get_instance_for_org(
        db, organization_id=ctx.organization_id, instance_id=instance_id
    )
    if instance.status not in (
        WorkflowStatus.REVIEWER_APPROVAL,
        WorkflowStatus.CHECKER_APPROVAL,
    ):
        raise ConflictError(
            f"Workflow in status '{instance.status.value}' is not awaiting approval."
        )

    current_stage = instance.status
    _enforce_approver_safeguards(db, instance=instance, ctx=ctx, stage=current_stage)

    completed = list(instance.completed_stages)
    if current_stage.value not in completed:
        completed.append(current_stage.value)
    instance.completed_stages = completed

    if (
        current_stage == WorkflowStatus.REVIEWER_APPROVAL
        and WorkflowStatus.CHECKER_APPROVAL.value in instance.required_stages
    ):
        next_status = WorkflowStatus.CHECKER_APPROVAL
        action = "reviewer_approved"
        if instance.assigned_checker_id:
            create_notification(
                db,
                organization_id=instance.organization_id,
                recipient_user_id=instance.assigned_checker_id,
                event_type="approval.checker_pending",
                title=f"Checker approval required: {instance.title}",
                message="Reviewer approved this transaction; awaiting Checker sign-off.",
                resource_type="workflow_instance",
                resource_id=instance.id,
            )
    else:
        next_status = WorkflowStatus.APPROVED
        action = (
            "checker_approved"
            if current_stage == WorkflowStatus.CHECKER_APPROVAL
            else "reviewer_approved"
        )
        _sync_approval_request(
            db,
            instance=instance,
            status=ApprovalStatus.APPROVED,
            actor_user_id=ctx.user_id,
            notes=payload.comment,
        )
        create_notification(
            db,
            organization_id=instance.organization_id,
            recipient_user_id=instance.submitted_by_user_id,
            event_type="approval.approved",
            title=f"Approved: {instance.title}",
            message="All required approval stages are complete. Ready for execution.",
            resource_type="workflow_instance",
            resource_id=instance.id,
        )

    instance.status = next_status
    _append_history(
        db,
        instance=instance,
        stage_name=current_stage.value,
        action=action,
        from_status=current_stage.value,
        to_status=next_status.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        comment=payload.comment,
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action=f"workflow_instance.{action}",
        resource_type="workflow_instance",
        resource_id=instance.id,
        after_state={"status": next_status.value, "completed_stages": completed},
    )
    db.commit()
    db.refresh(instance)
    return instance


def reject_or_request_correction(
    db: Session,
    *,
    ctx: TenantContext,
    instance_id: uuid.UUID,
    payload: WorkflowRejectRequest,
    require_correction: bool = False,
) -> WorkflowInstance:
    instance = get_instance_for_org(
        db, organization_id=ctx.organization_id, instance_id=instance_id
    )
    if instance.status not in (
        WorkflowStatus.REVIEWER_APPROVAL,
        WorkflowStatus.CHECKER_APPROVAL,
        WorkflowStatus.SUBMITTED,
    ):
        raise ConflictError(f"Cannot reject workflow in status '{instance.status.value}'.")

    if instance.status in (WorkflowStatus.REVIEWER_APPROVAL, WorkflowStatus.CHECKER_APPROVAL):
        _enforce_approver_safeguards(db, instance=instance, ctx=ctx, stage=instance.status)

    prev_status = instance.status.value
    target_status = (
        WorkflowStatus.REQUIRES_CORRECTION if require_correction else WorkflowStatus.REJECTED
    )
    action = "returned_for_correction" if require_correction else "rejected"

    instance.status = target_status
    instance.rejection_reason = payload.reason.strip()
    _sync_approval_request(
        db,
        instance=instance,
        status=ApprovalStatus.REJECTED,
        actor_user_id=ctx.user_id,
        notes=payload.reason.strip(),
    )
    _append_history(
        db,
        instance=instance,
        stage_name=prev_status,
        action=action,
        from_status=prev_status,
        to_status=target_status.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        comment=payload.comment,
        reason=payload.reason.strip(),
    )
    create_notification(
        db,
        organization_id=instance.organization_id,
        recipient_user_id=instance.submitted_by_user_id,
        event_type=f"approval.{action}",
        title=f"{'Correction requested' if require_correction else 'Rejected'}: {instance.title}",
        message=f"Reason: {payload.reason.strip()}",
        resource_type="workflow_instance",
        resource_id=instance.id,
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action=f"workflow_instance.{action}",
        resource_type="workflow_instance",
        resource_id=instance.id,
        after_state={"status": target_status.value, "reason": payload.reason.strip()},
    )
    db.commit()
    db.refresh(instance)
    return instance


def cancel_workflow_instance(
    db: Session,
    *,
    ctx: TenantContext,
    instance_id: uuid.UUID,
    reason: str | None = None,
) -> WorkflowInstance:
    instance = get_instance_for_org(
        db, organization_id=ctx.organization_id, instance_id=instance_id
    )
    if instance.status in (WorkflowStatus.COMPLETED, WorkflowStatus.CANCELLED):
        raise ConflictError(f"Workflow in status '{instance.status.value}' cannot be cancelled.")

    if ctx.user_id != instance.submitted_by_user_id and ctx.role not in (
        Role.ADMINISTRATOR,
        Role.ORGANIZATION_OWNER,
        Role.SUPER_ADMIN,
    ):
        raise ForbiddenError("Only the submitter or an administrator can cancel this workflow.")

    prev_status = instance.status.value
    instance.status = WorkflowStatus.CANCELLED
    _sync_approval_request(
        db,
        instance=instance,
        status=ApprovalStatus.CANCELLED,
        actor_user_id=ctx.user_id,
        notes=reason,
    )
    _append_history(
        db,
        instance=instance,
        stage_name=prev_status,
        action="cancelled",
        from_status=prev_status,
        to_status=WorkflowStatus.CANCELLED.value,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        reason=reason,
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="workflow_instance.cancelled",
        resource_type="workflow_instance",
        resource_id=instance.id,
        after_state={"status": WorkflowStatus.CANCELLED.value},
    )
    db.commit()
    db.refresh(instance)
    return instance
