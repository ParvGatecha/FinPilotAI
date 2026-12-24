"""Multi-tenant security context, JWT verification, and granular RBAC permissions."""

from __future__ import annotations

import enum
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import jwt
from fastapi import Depends, Header
from jwt import InvalidTokenError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db, set_rls_context
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.logging import organization_id_ctx, user_id_ctx

if TYPE_CHECKING:
    from app.modules.users.models import UserProfile


class Role(enum.StrEnum):
    """Organization-scoped RBAC roles."""

    SUPER_ADMIN = "super_admin"
    ORGANIZATION_OWNER = "organization_owner"
    ADMINISTRATOR = "administrator"
    ACCOUNTANT = "accountant"
    REVIEWER = "reviewer"
    CHECKER = "checker"
    EMPLOYEE = "employee"
    READ_ONLY = "read_only"


class Permission(enum.StrEnum):
    """Granular permissions enforced across FinPilot AI operations."""

    INVOICES_VIEW = "invoices:view"
    INVOICES_CREATE = "invoices:create"
    INVOICES_EDIT = "invoices:edit"
    INVOICES_APPROVE = "invoices:approve"
    VOUCHERS_POST = "vouchers:post"
    REPORTS_VIEW = "reports:view"
    INTEGRATIONS_MANAGE = "integrations:manage"
    USERS_MANAGE = "users:manage"
    ORGANIZATION_SETTINGS_MANAGE = "organization_settings:manage"


ROLE_LABELS: dict[Role, str] = {
    Role.SUPER_ADMIN: "Super Admin",
    Role.ORGANIZATION_OWNER: "Organization Owner",
    Role.ADMINISTRATOR: "Administrator",
    Role.ACCOUNTANT: "Accountant",
    Role.REVIEWER: "Reviewer",
    Role.CHECKER: "Checker",
    Role.EMPLOYEE: "Employee",
    Role.READ_ONLY: "Read Only",
}

PERMISSION_DESCRIPTIONS: dict[Permission, str] = {
    Permission.INVOICES_VIEW: "Viewing invoices",
    Permission.INVOICES_CREATE: "Creating invoices",
    Permission.INVOICES_EDIT: "Editing invoices",
    Permission.INVOICES_APPROVE: "Approving invoices",
    Permission.VOUCHERS_POST: "Posting vouchers",
    Permission.REPORTS_VIEW: "Viewing financial reports",
    Permission.INTEGRATIONS_MANAGE: "Managing integrations",
    Permission.USERS_MANAGE: "Managing users",
    Permission.ORGANIZATION_SETTINGS_MANAGE: "Managing organization settings",
}

ALL_PERMISSIONS: frozenset[Permission] = frozenset(Permission)

DEFAULT_ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SUPER_ADMIN: ALL_PERMISSIONS,
    Role.ORGANIZATION_OWNER: ALL_PERMISSIONS,
    Role.ADMINISTRATOR: ALL_PERMISSIONS,
    Role.ACCOUNTANT: frozenset(
        {
            Permission.INVOICES_VIEW,
            Permission.INVOICES_CREATE,
            Permission.INVOICES_EDIT,
            Permission.VOUCHERS_POST,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.REVIEWER: frozenset(
        {
            Permission.INVOICES_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.CHECKER: frozenset(
        {
            Permission.INVOICES_VIEW,
            Permission.INVOICES_APPROVE,
            Permission.VOUCHERS_POST,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.EMPLOYEE: frozenset(
        {
            Permission.INVOICES_VIEW,
            Permission.INVOICES_CREATE,
        }
    ),
    Role.READ_ONLY: frozenset(
        {
            Permission.INVOICES_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
}


@dataclass(frozen=True)
class AuthenticatedIdentity:
    """Verified Supabase JWT identity independent of a selected tenant."""

    supabase_user_id: str
    email: str | None
    email_verified: bool
    claims: dict[str, object]


@dataclass(frozen=True)
class TenantContext:
    """Verified actor, organization membership, and effective permissions."""

    user_id: uuid.UUID
    supabase_user_id: str
    organization_id: uuid.UUID
    role: Role
    permissions: frozenset[Permission]
    email: str | None = None


def decode_supabase_jwt(token: str) -> dict[str, object]:
    """Decode and verify a Supabase-issued JWT using SUPABASE_JWT_SECRET."""
    settings = get_settings()
    if not settings.supabase_jwt_secret:
        raise UnauthorizedError("Authentication provider secret is not configured.")
    try:
        payload = jwt.decode(
            token,
            settings.supabase_jwt_secret,
            algorithms=["HS256"],
            options={
                "verify_aud": False,
                "require": ["exp", "sub"],
            },
        )
    except InvalidTokenError as exc:
        raise UnauthorizedError("Invalid or expired authentication token.") from exc
    return dict(payload)


def get_bearer_token(authorization: str | None = Header(default=None)) -> str:
    """Extract raw Bearer token from Authorization header."""
    if not authorization or not authorization.startswith("Bearer "):
        raise UnauthorizedError("Missing Bearer token.")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise UnauthorizedError("Empty Bearer token.")
    return token


def get_authenticated_identity(
    token: str = Depends(get_bearer_token),
) -> AuthenticatedIdentity:
    """Verify the Supabase JWT and extract subject identity."""
    claims = decode_supabase_jwt(token)
    sub = str(claims.get("sub", "")).strip()
    if not sub:
        raise UnauthorizedError("Malformed identity subject claim.")

    email_raw = claims.get("email")
    email = str(email_raw) if email_raw else None

    user_metadata = claims.get("user_metadata")
    email_verified = bool(claims.get("email_confirmed_at"))
    if isinstance(user_metadata, dict) and user_metadata.get("email_verified") is True:
        email_verified = True

    return AuthenticatedIdentity(
        supabase_user_id=sub,
        email=email,
        email_verified=email_verified,
        claims=claims,
    )


def get_current_user(
    identity: AuthenticatedIdentity = Depends(get_authenticated_identity),
    db: Session = Depends(get_db),
) -> UserProfile:
    """Resolve the active platform user profile from the verified JWT identity."""
    from app.modules.users.models import UserProfile

    user = db.scalar(
        select(UserProfile).where(UserProfile.supabase_user_id == identity.supabase_user_id)
    )
    if user is None:
        raise UnauthorizedError("User profile is not provisioned.")
    if not user.is_active:
        raise ForbiddenError("User account is deactivated.")

    set_rls_context(db, user_id=user.id)
    user_id_ctx.set(str(user.id))
    return user


def get_current_tenant_context(
    current_user: UserProfile = Depends(get_current_user),
    x_organization_id: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> TenantContext:
    """Verify organization membership, resolve permissions, and bind RLS context."""
    from app.modules.organizations.models import Organization
    from app.modules.users.models import OrganizationMember, RolePermission

    if not x_organization_id:
        raise UnauthorizedError("Missing X-Organization-ID header.")

    try:
        org_id = uuid.UUID(x_organization_id)
    except ValueError as exc:
        raise UnauthorizedError("Malformed X-Organization-ID header.") from exc

    organization = db.scalar(
        select(Organization).where(
            Organization.id == org_id,
            Organization.is_active.is_(True),
        )
    )
    if organization is None:
        raise ForbiddenError("Organization is inactive or inaccessible.")

    membership = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_id == current_user.id,
            OrganizationMember.is_active.is_(True),
        )
    )
    if membership is None:
        raise ForbiddenError("You are not an active member of this organization.")

    granted_rows = db.scalars(
        select(RolePermission).where(
            RolePermission.organization_id == org_id,
            RolePermission.role == membership.role,
            RolePermission.granted.is_(True),
        )
    ).all()

    if granted_rows:
        permissions = frozenset(row.permission for row in granted_rows)
    else:
        has_any_rows = db.scalar(
            select(RolePermission.id).where(
                RolePermission.organization_id == org_id,
                RolePermission.role == membership.role,
            )
        )
        permissions = (
            frozenset() if has_any_rows is not None else DEFAULT_ROLE_PERMISSIONS[membership.role]
        )

    set_rls_context(db, user_id=current_user.id, organization_id=org_id)
    organization_id_ctx.set(str(org_id))
    user_id_ctx.set(str(current_user.id))

    return TenantContext(
        user_id=current_user.id,
        supabase_user_id=current_user.supabase_user_id,
        organization_id=org_id,
        role=membership.role,
        permissions=permissions,
        email=current_user.email,
    )


def require_roles(*allowed_roles: Role) -> Callable[[TenantContext], TenantContext]:
    """FastAPI dependency enforcing organization-scoped RBAC roles."""

    def _guard(ctx: TenantContext = Depends(get_current_tenant_context)) -> TenantContext:
        if ctx.role not in allowed_roles:
            raise ForbiddenError(
                f"Role '{ctx.role.value}' is not authorized to perform this operation."
            )
        return ctx

    return _guard


def require_permission(
    *required_permissions: Permission,
) -> Callable[[TenantContext], TenantContext]:
    """FastAPI dependency enforcing granular organization-scoped permissions."""

    def _guard(ctx: TenantContext = Depends(get_current_tenant_context)) -> TenantContext:
        missing = [perm.value for perm in required_permissions if perm not in ctx.permissions]
        if missing:
            raise ForbiddenError(f"Missing required permission(s): {', '.join(missing)}.")
        return ctx

    return _guard
