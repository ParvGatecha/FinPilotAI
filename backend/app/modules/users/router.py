"""Users, team members, invitations, and role-permission API router."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    Permission,
    Role,
    TenantContext,
    get_current_tenant_context,
    get_current_user,
    require_permission,
)
from app.modules.users import service
from app.modules.users.models import UserProfile
from app.modules.users.schemas import (
    InvitationAcceptRequest,
    InvitationAcceptResponse,
    InvitationCreate,
    InvitationResponse,
    MemberResponse,
    MemberRoleUpdate,
    RolePermissionMatrixItem,
    RolePermissionsUpdate,
    UserProfileResponse,
    UserProfileUpdate,
)

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "users",
        "status": "active",
        "description": "User profiles, organization members, invitations, and RBAC permissions.",
    }


@router.get("/me", response_model=UserProfileResponse)
def get_my_profile(
    current_user: UserProfile = Depends(get_current_user),
) -> UserProfileResponse:
    return UserProfileResponse.model_validate(current_user)


@router.patch("/me", response_model=UserProfileResponse)
def update_my_profile(
    payload: UserProfileUpdate,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfileResponse:
    return service.update_user_profile(db, user=current_user, payload=payload)


@router.get("/members", response_model=list[MemberResponse])
def list_members(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[MemberResponse]:
    return service.list_organization_members(db, ctx=ctx)


@router.patch("/members/{member_id}/role", response_model=MemberResponse)
def update_member_role(
    member_id: uuid.UUID,
    payload: MemberRoleUpdate,
    ctx: TenantContext = Depends(require_permission(Permission.USERS_MANAGE)),
    db: Session = Depends(get_db),
) -> MemberResponse:
    return service.update_member_role(db, ctx=ctx, member_id=member_id, new_role=payload.role)


@router.delete("/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    member_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.USERS_MANAGE)),
    db: Session = Depends(get_db),
) -> None:
    service.remove_member(db, ctx=ctx, member_id=member_id)


@router.get("/invitations", response_model=list[InvitationResponse])
def list_invitations(
    ctx: TenantContext = Depends(require_permission(Permission.USERS_MANAGE)),
    db: Session = Depends(get_db),
) -> list[InvitationResponse]:
    return service.list_invitations(db, ctx=ctx)


@router.post(
    "/invitations",
    response_model=InvitationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_invitation(
    payload: InvitationCreate,
    ctx: TenantContext = Depends(require_permission(Permission.USERS_MANAGE)),
    db: Session = Depends(get_db),
) -> InvitationResponse:
    return service.create_invitation(db, ctx=ctx, payload=payload)


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_invitation(
    invitation_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.USERS_MANAGE)),
    db: Session = Depends(get_db),
) -> None:
    service.revoke_invitation(db, ctx=ctx, invitation_id=invitation_id)


@router.post("/invitations/accept", response_model=InvitationAcceptResponse)
def accept_invitation(
    payload: InvitationAcceptRequest,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InvitationAcceptResponse:
    return service.accept_invitation(db, user=current_user, raw_token=payload.token)


@router.get("/roles/permissions", response_model=list[RolePermissionMatrixItem])
def list_role_permissions(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[RolePermissionMatrixItem]:
    return service.list_role_permissions(db, ctx=ctx)


@router.put("/roles/{role}/permissions", response_model=RolePermissionMatrixItem)
def update_role_permissions(
    role: Role,
    payload: RolePermissionsUpdate,
    ctx: TenantContext = Depends(require_permission(Permission.USERS_MANAGE)),
    db: Session = Depends(get_db),
) -> RolePermissionMatrixItem:
    return service.update_role_permissions(db, ctx=ctx, role=role, payload=payload)
