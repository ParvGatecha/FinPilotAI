"""Domain service for user profiles, team memberships, invitations, and role permissions."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import set_rls_context
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.security import (
    PERMISSION_DESCRIPTIONS,
    ROLE_LABELS,
    Permission,
    Role,
    TenantContext,
)
from app.modules.audit.service import record_audit_log
from app.modules.organizations.models import Organization
from app.modules.payroll.models import PayrollEmployee
from app.modules.users.models import (
    Invitation,
    InvitationStatus,
    OrganizationMember,
    RolePermission,
    UserProfile,
)
from app.modules.users.schemas import (
    InvitationAcceptResponse,
    InvitationCreate,
    InvitationResponse,
    MemberResponse,
    PermissionEntry,
    RolePermissionMatrixItem,
    RolePermissionsUpdate,
    UserProfileResponse,
    UserProfileUpdate,
)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def update_user_profile(
    db: Session,
    *,
    user: UserProfile,
    payload: UserProfileUpdate,
) -> UserProfileResponse:
    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()
    if payload.phone is not None:
        user.phone = payload.phone.strip() or None
    if payload.job_title is not None:
        user.job_title = payload.job_title.strip() or None
    if payload.avatar_url is not None:
        user.avatar_url = payload.avatar_url.strip() or None

    db.commit()
    db.refresh(user)
    return UserProfileResponse.model_validate(user)


def sync_payroll_employee_to_team(
    db: Session,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    employee: PayrollEmployee,
) -> bool:
    """Link a payroll employee with an email to a UserProfile and OrganizationMember."""
    raw_email = (employee.email or "").strip().lower()
    if not raw_email:
        return False

    profile = db.scalar(select(UserProfile).where(UserProfile.email == raw_email))
    changed = False
    if profile is None:
        profile = UserProfile(
            supabase_user_id=f"payroll-emp-{uuid.uuid4().hex}",
            email=raw_email,
            full_name=employee.full_name.strip(),
            phone=employee.phone,
            job_title=employee.designation or employee.department,
            email_verified=True,
            is_active=employee.is_active,
        )
        db.add(profile)
        db.flush()
        changed = True
    elif not profile.job_title and (employee.designation or employee.department):
        profile.job_title = employee.designation or employee.department
        changed = True

    if employee.user_profile_id != profile.id:
        employee.user_profile_id = profile.id
        changed = True

    member = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == profile.id,
        )
    )
    if member is None:
        db.add(
            OrganizationMember(
                organization_id=organization_id,
                user_id=profile.id,
                role=Role.EMPLOYEE,
                invited_by_user_id=actor_user_id,
                is_active=employee.is_active,
            )
        )
        changed = True
    elif not member.is_active and employee.is_active:
        member.is_active = True
        changed = True

    return changed


def list_organization_members(db: Session, *, ctx: TenantContext) -> list[MemberResponse]:
    unlinked_emps = list(
        db.scalars(
            select(PayrollEmployee).where(
                PayrollEmployee.organization_id == ctx.organization_id,
                PayrollEmployee.is_active.is_(True),
                PayrollEmployee.user_profile_id.is_(None),
                PayrollEmployee.email.is_not(None),
            )
        ).all()
    )
    if unlinked_emps:
        did_sync = False
        for emp in unlinked_emps:
            if sync_payroll_employee_to_team(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                employee=emp,
            ):
                did_sync = True
        if did_sync:
            db.commit()
            set_rls_context(db, user_id=ctx.user_id, organization_id=ctx.organization_id)

    rows = db.execute(
        select(OrganizationMember, UserProfile)
        .join(UserProfile, UserProfile.id == OrganizationMember.user_id)
        .where(
            OrganizationMember.organization_id == ctx.organization_id,
            OrganizationMember.is_active.is_(True),
        )
        .order_by(OrganizationMember.joined_at.asc())
    ).all()

    return [
        MemberResponse(
            member_id=member.id,
            user_id=profile.id,
            organization_id=member.organization_id,
            email=profile.email,
            full_name=profile.full_name,
            job_title=profile.job_title,
            role=member.role,
            role_label=ROLE_LABELS[member.role],
            is_active=member.is_active,
            joined_at=member.joined_at,
        )
        for member, profile in rows
    ]


def _ensure_not_sole_owner(
    db: Session,
    *,
    organization_id: uuid.UUID,
    target_member: OrganizationMember,
    new_role: Role | None = None,
    deactivating: bool = False,
) -> None:
    if target_member.role != Role.ORGANIZATION_OWNER:
        return
    if not deactivating and new_role == Role.ORGANIZATION_OWNER:
        return
    active_owners = db.scalars(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.role == Role.ORGANIZATION_OWNER,
            OrganizationMember.is_active.is_(True),
        )
    ).all()
    if len(active_owners) <= 1:
        raise ConflictError("Organization must retain at least one active Organization Owner.")


def update_member_role(
    db: Session,
    *,
    ctx: TenantContext,
    member_id: uuid.UUID,
    new_role: Role,
) -> MemberResponse:
    row = db.execute(
        select(OrganizationMember, UserProfile)
        .join(UserProfile, UserProfile.id == OrganizationMember.user_id)
        .where(
            OrganizationMember.id == member_id,
            OrganizationMember.organization_id == ctx.organization_id,
        )
    ).first()
    if row is None:
        raise NotFoundError("Organization member not found.")

    member, profile = row
    _ensure_not_sole_owner(
        db,
        organization_id=ctx.organization_id,
        target_member=member,
        new_role=new_role,
    )

    previous_role = member.role.value
    member.role = new_role
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="member.role_updated",
        resource_type="organization_member",
        resource_id=member.id,
        before_state={"role": previous_role},
        after_state={"role": new_role.value},
    )
    db.commit()
    db.refresh(member)

    return MemberResponse(
        member_id=member.id,
        user_id=profile.id,
        organization_id=member.organization_id,
        email=profile.email,
        full_name=profile.full_name,
        job_title=profile.job_title,
        role=member.role,
        role_label=ROLE_LABELS[member.role],
        is_active=member.is_active,
        joined_at=member.joined_at,
    )


def remove_member(
    db: Session,
    *,
    ctx: TenantContext,
    member_id: uuid.UUID,
) -> None:
    member = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.id == member_id,
            OrganizationMember.organization_id == ctx.organization_id,
        )
    )
    if member is None:
        raise NotFoundError("Organization member not found.")

    _ensure_not_sole_owner(
        db,
        organization_id=ctx.organization_id,
        target_member=member,
        deactivating=True,
    )
    member.is_active = False
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="member.removed",
        resource_type="organization_member",
        resource_id=member.id,
        before_state={"is_active": True, "role": member.role.value},
        after_state={"is_active": False},
    )
    db.commit()


def list_invitations(db: Session, *, ctx: TenantContext) -> list[InvitationResponse]:
    rows = db.scalars(
        select(Invitation)
        .where(Invitation.organization_id == ctx.organization_id)
        .order_by(Invitation.created_at.desc())
    ).all()
    return [InvitationResponse.model_validate(item) for item in rows]


def create_invitation(
    db: Session,
    *,
    ctx: TenantContext,
    payload: InvitationCreate,
) -> InvitationResponse:
    email = payload.email.strip().lower()
    existing_member = db.scalar(
        select(OrganizationMember.id)
        .join(UserProfile, UserProfile.id == OrganizationMember.user_id)
        .where(
            OrganizationMember.organization_id == ctx.organization_id,
            OrganizationMember.is_active.is_(True),
            UserProfile.email == email,
        )
    )
    if existing_member is not None:
        raise ConflictError(f"User '{email}' is already an active member of this organization.")

    existing_invite = db.scalar(
        select(Invitation).where(
            Invitation.organization_id == ctx.organization_id,
            Invitation.email == email,
            Invitation.status == InvitationStatus.PENDING,
        )
    )
    if existing_invite is not None:
        existing_invite.status = InvitationStatus.REVOKED

    raw_token = secrets.token_urlsafe(32)
    invitation = Invitation(
        organization_id=ctx.organization_id,
        email=email,
        role=payload.role,
        token_hash=_hash_token(raw_token),
        status=InvitationStatus.PENDING,
        invited_by_user_id=ctx.user_id,
        expires_at=datetime.now(UTC) + timedelta(days=payload.expires_in_days),
    )
    db.add(invitation)
    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="invitation.created",
        resource_type="invitation",
        resource_id=invitation.id,
        after_state={"email": email, "role": payload.role.value},
    )
    db.commit()
    db.refresh(invitation)

    response = InvitationResponse.model_validate(invitation)
    response.invite_token = raw_token
    return response


def revoke_invitation(
    db: Session,
    *,
    ctx: TenantContext,
    invitation_id: uuid.UUID,
) -> None:
    invitation = db.scalar(
        select(Invitation).where(
            Invitation.id == invitation_id,
            Invitation.organization_id == ctx.organization_id,
        )
    )
    if invitation is None:
        raise NotFoundError("Invitation not found in this organization.")
    invitation.status = InvitationStatus.REVOKED
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="invitation.revoked",
        resource_type="invitation",
        resource_id=invitation.id,
        after_state={"status": InvitationStatus.REVOKED.value},
    )
    db.commit()


def accept_invitation(
    db: Session,
    *,
    user: UserProfile,
    raw_token: str,
) -> InvitationAcceptResponse:
    token_hash = _hash_token(raw_token.strip())
    invitation = db.scalar(select(Invitation).where(Invitation.token_hash == token_hash))
    if invitation is None:
        raise NotFoundError("Invitation token is invalid.")

    set_rls_context(db, user_id=user.id, organization_id=invitation.organization_id)

    if invitation.status != InvitationStatus.PENDING:
        raise ConflictError(f"Invitation is no longer active (status: {invitation.status.value}).")

    if _ensure_utc(invitation.expires_at) < datetime.now(UTC):
        invitation.status = InvitationStatus.EXPIRED
        db.commit()
        raise AppError(
            message="Invitation has expired.",
            code="INVITATION_EXPIRED",
            status_code=status.HTTP_410_GONE,
        )

    if invitation.email.lower() != user.email.lower():
        raise ForbiddenError("This invitation was issued for a different email address.")

    org = db.scalar(select(Organization).where(Organization.id == invitation.organization_id))
    if org is None or not org.is_active:
        raise NotFoundError("Target organization is inactive or unavailable.")

    membership = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == invitation.organization_id,
            OrganizationMember.user_id == user.id,
        )
    )
    if membership is None:
        membership = OrganizationMember(
            organization_id=invitation.organization_id,
            user_id=user.id,
            role=invitation.role,
            invited_by_user_id=invitation.invited_by_user_id,
            is_active=True,
        )
        db.add(membership)
    else:
        membership.role = invitation.role
        membership.is_active = True

    invitation.status = InvitationStatus.ACCEPTED
    invitation.accepted_by_user_id = user.id
    invitation.accepted_at = datetime.now(UTC)

    record_audit_log(
        db,
        organization_id=invitation.organization_id,
        actor_user_id=user.id,
        action="invitation.accepted",
        resource_type="invitation",
        resource_id=invitation.id,
        after_state={"user_id": str(user.id), "role": invitation.role.value},
    )
    db.commit()

    return InvitationAcceptResponse(
        organization_id=org.id,
        organization_name=org.name,
        role=invitation.role,
        message=f"Joined {org.name} as {ROLE_LABELS[invitation.role]}.",
    )


def list_role_permissions(
    db: Session,
    *,
    ctx: TenantContext,
) -> list[RolePermissionMatrixItem]:
    rows = db.scalars(
        select(RolePermission).where(RolePermission.organization_id == ctx.organization_id)
    ).all()
    matrix_map: dict[tuple[Role, Permission], bool] = {
        (row.role, row.permission): row.granted for row in rows
    }

    items: list[RolePermissionMatrixItem] = []
    for role in Role:
        entries = [
            PermissionEntry(
                permission=perm,
                description=PERMISSION_DESCRIPTIONS[perm],
                granted=matrix_map.get((role, perm), False),
            )
            for perm in Permission
        ]
        items.append(
            RolePermissionMatrixItem(
                role=role,
                role_label=ROLE_LABELS[role],
                permissions=entries,
            )
        )
    return items


def update_role_permissions(
    db: Session,
    *,
    ctx: TenantContext,
    role: Role,
    payload: RolePermissionsUpdate,
) -> RolePermissionMatrixItem:
    granted_set = set(payload.granted_permissions)
    if role in (Role.ORGANIZATION_OWNER, Role.SUPER_ADMIN) and (
        Permission.USERS_MANAGE not in granted_set
        or Permission.ORGANIZATION_SETTINGS_MANAGE not in granted_set
    ):
        raise ConflictError(
            f"{ROLE_LABELS[role]} must retain user and organization settings permissions."
        )

    existing_rows = {
        row.permission: row
        for row in db.scalars(
            select(RolePermission).where(
                RolePermission.organization_id == ctx.organization_id,
                RolePermission.role == role,
            )
        ).all()
    }

    for perm in Permission:
        is_granted = perm in granted_set
        row = existing_rows.get(perm)
        if row is None:
            db.add(
                RolePermission(
                    organization_id=ctx.organization_id,
                    role=role,
                    permission=perm,
                    granted=is_granted,
                )
            )
        else:
            row.granted = is_granted

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="role_permissions.updated",
        resource_type="role_permissions",
        resource_id=role.value,
        after_state={"granted_permissions": sorted(p.value for p in granted_set)},
    )
    db.commit()

    return RolePermissionMatrixItem(
        role=role,
        role_label=ROLE_LABELS[role],
        permissions=[
            PermissionEntry(
                permission=perm,
                description=PERMISSION_DESCRIPTIONS[perm],
                granted=(perm in granted_set),
            )
            for perm in Permission
        ],
    )
