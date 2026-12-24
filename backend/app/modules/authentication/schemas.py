"""Pydantic schemas for Supabase-backed authentication endpoints."""

import uuid

from pydantic import BaseModel, ConfigDict, Field


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    redirect_to: str | None = None


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    redirect_to: str | None = None


class ResetPasswordRequest(BaseModel):
    access_token: str = Field(min_length=10)
    new_password: str = Field(min_length=8, max_length=128)


class ResendVerificationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    redirect_to: str | None = None


class VerifyEmailRequest(BaseModel):
    token_hash: str = Field(min_length=6)
    type: str = Field(default="signup")


class RefreshSessionRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class OrganizationMembershipSummary(BaseModel):
    organization_id: uuid.UUID
    organization_name: str
    organization_slug: str
    role: str
    base_currency: str


class AuthenticatedUserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    supabase_user_id: str
    email: str
    full_name: str
    email_verified: bool
    is_super_admin: bool


class RegisterResponse(BaseModel):
    user: AuthenticatedUserSummary
    requires_email_verification: bool
    access_token: str | None = None
    refresh_token: str | None = None
    message: str


class AuthSessionResponse(BaseModel):
    access_token: str
    refresh_token: str | None = None
    token_type: str = "bearer"
    expires_in: int | None = None
    user: AuthenticatedUserSummary
    organizations: list[OrganizationMembershipSummary]


class MessageResponse(BaseModel):
    message: str


class MeResponse(BaseModel):
    user: AuthenticatedUserSummary
    organizations: list[OrganizationMembershipSummary]
