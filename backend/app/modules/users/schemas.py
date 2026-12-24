"""Pydantic schemas for user profiles, team members, invitations, and RBAC permissions."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.core.security import Permission, Role


class UserProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    supabase_user_id: str
    email: str
    full_name: str
    phone: str | None
    job_title: str | None
    avatar_url: str | None
    email_verified: bool
    is_super_admin: bool
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime


class UserProfileUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    phone: str | None = Field(default=None, max_length=32)
    job_title: str | None = Field(default=None, max_length=120)
    avatar_url: str | None = Field(default=None, max_length=500)


class MemberResponse(BaseModel):
    member_id: uuid.UUID
    user_id: uuid.UUID
    organization_id: uuid.UUID
    email: str
    full_name: str
    job_title: str | None
    role: Role
    role_label: str
    is_active: bool
    joined_at: datetime


class MemberRoleUpdate(BaseModel):
    role: Role


class InvitationCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Role = Role.ACCOUNTANT
    expires_in_days: int = Field(default=7, ge=1, le=30)


class InvitationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    email: str
    role: Role
    status: str
    expires_at: datetime
    accepted_at: datetime | None
    created_at: datetime
    invite_token: str | None = None


class InvitationAcceptRequest(BaseModel):
    token: str = Field(min_length=16, max_length=256)


class InvitationAcceptResponse(BaseModel):
    organization_id: uuid.UUID
    organization_name: str
    role: Role
    message: str


class PermissionEntry(BaseModel):
    permission: Permission
    description: str
    granted: bool


class RolePermissionMatrixItem(BaseModel):
    role: Role
    role_label: str
    permissions: list[PermissionEntry]


class RolePermissionsUpdate(BaseModel):
    granted_permissions: list[Permission]
