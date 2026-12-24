"""Authentication service coordinating Supabase Auth with local UserProfile state."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import set_rls_context
from app.core.exceptions import AppError, UnauthorizedError
from app.modules.authentication.schemas import (
    AuthenticatedUserSummary,
    AuthSessionResponse,
    LoginRequest,
    MeResponse,
    OrganizationMembershipSummary,
    RefreshSessionRequest,
    RegisterRequest,
    RegisterResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    VerifyEmailRequest,
)
from app.modules.authentication.supabase_client import SupabaseAuthClient
from app.modules.organizations.models import Organization
from app.modules.users.models import OrganizationMember, UserProfile


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _extract_email_verified(supabase_user: dict[str, Any]) -> bool:
    if supabase_user.get("email_confirmed_at") or supabase_user.get("confirmed_at"):
        return True
    metadata = supabase_user.get("user_metadata")
    return bool(isinstance(metadata, dict) and metadata.get("email_verified") is True)


def _sync_user_profile(
    db: Session,
    *,
    supabase_user: dict[str, Any],
    fallback_email: str,
    fallback_full_name: str | None = None,
    mark_login: bool = False,
) -> UserProfile:
    supabase_user_id = str(supabase_user["id"])
    email = _normalize_email(str(supabase_user.get("email") or fallback_email))
    metadata = supabase_user.get("user_metadata")
    meta_name = (
        str(metadata.get("full_name")).strip()
        if isinstance(metadata, dict) and metadata.get("full_name")
        else None
    )
    full_name = meta_name or fallback_full_name or email.split("@")[0]
    email_verified = _extract_email_verified(supabase_user)

    profile = db.scalar(select(UserProfile).where(UserProfile.supabase_user_id == supabase_user_id))
    if profile is None:
        profile = db.scalar(select(UserProfile).where(UserProfile.email == email))

    if profile is None:
        profile = UserProfile(
            supabase_user_id=supabase_user_id,
            email=email,
            full_name=full_name,
            email_verified=email_verified,
            last_login_at=datetime.now(UTC) if mark_login else None,
        )
        db.add(profile)
    else:
        profile.supabase_user_id = supabase_user_id
        profile.email = email
        if email_verified:
            profile.email_verified = True
        if mark_login:
            profile.last_login_at = datetime.now(UTC)

    db.commit()
    db.refresh(profile)
    return profile


def get_user_organization_summaries(
    db: Session,
    *,
    user_id: Any,
) -> list[OrganizationMembershipSummary]:
    # Bind PostgreSQL RLS user context so organization/member policies allow reading
    # memberships immediately after unauthenticated login/refresh/verify transactions.
    set_rls_context(db, user_id=user_id)
    rows = db.execute(
        select(Organization, OrganizationMember)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(
            OrganizationMember.user_id == user_id,
            OrganizationMember.is_active.is_(True),
            Organization.is_active.is_(True),
        )
        .order_by(Organization.created_at.asc())
    ).all()

    return [
        OrganizationMembershipSummary(
            organization_id=org.id,
            organization_name=org.name,
            organization_slug=org.slug,
            role=member.role.value,
            base_currency=org.base_currency,
        )
        for org, member in rows
    ]


def register_user(
    db: Session,
    auth_client: SupabaseAuthClient,
    payload: RegisterRequest,
) -> RegisterResponse:
    email = _normalize_email(payload.email)
    result = auth_client.sign_up(
        email=email,
        password=payload.password,
        full_name=payload.full_name.strip(),
        email_redirect_to=payload.redirect_to,
    )
    if result.user is None or "id" not in result.user:
        raise AppError("Registration did not return a valid Supabase user record.", status_code=502)

    profile = _sync_user_profile(
        db,
        supabase_user=result.user,
        fallback_email=email,
        fallback_full_name=payload.full_name.strip(),
    )
    session = result.session or {}
    access_token = str(session["access_token"]) if session.get("access_token") else None
    refresh_token = str(session["refresh_token"]) if session.get("refresh_token") else None
    requires_verification = not profile.email_verified and access_token is None

    return RegisterResponse(
        user=AuthenticatedUserSummary.model_validate(profile),
        requires_email_verification=requires_verification,
        access_token=access_token,
        refresh_token=refresh_token,
        message=(
            "Registration successful. Please verify your email address before signing in."
            if requires_verification
            else "Registration successful."
        ),
    )


def login_user(
    db: Session,
    auth_client: SupabaseAuthClient,
    payload: LoginRequest,
) -> AuthSessionResponse:
    email = _normalize_email(payload.email)
    result = auth_client.sign_in_with_password(email=email, password=payload.password)
    if not result.session or not result.session.get("access_token") or not result.user:
        raise UnauthorizedError("Authentication failed.")

    profile = _sync_user_profile(
        db,
        supabase_user=result.user,
        fallback_email=email,
        mark_login=True,
    )
    if not profile.is_active:
        raise UnauthorizedError("User account is deactivated.")

    orgs = get_user_organization_summaries(db, user_id=profile.id)
    expires_raw = result.session.get("expires_in")
    expires_in = int(expires_raw) if isinstance(expires_raw, (int, float)) else None

    return AuthSessionResponse(
        access_token=str(result.session["access_token"]),
        refresh_token=(
            str(result.session["refresh_token"]) if result.session.get("refresh_token") else None
        ),
        expires_in=expires_in,
        user=AuthenticatedUserSummary.model_validate(profile),
        organizations=orgs,
    )


def refresh_user_session(
    db: Session,
    auth_client: SupabaseAuthClient,
    payload: RefreshSessionRequest,
) -> AuthSessionResponse:
    result = auth_client.refresh_session(refresh_token=payload.refresh_token)
    if not result.session or not result.session.get("access_token") or not result.user:
        raise UnauthorizedError("Session refresh failed.")

    profile = _sync_user_profile(
        db,
        supabase_user=result.user,
        fallback_email=str(result.user.get("email") or ""),
    )
    orgs = get_user_organization_summaries(db, user_id=profile.id)
    expires_raw = result.session.get("expires_in")
    expires_in = int(expires_raw) if isinstance(expires_raw, (int, float)) else None

    return AuthSessionResponse(
        access_token=str(result.session["access_token"]),
        refresh_token=(
            str(result.session["refresh_token"]) if result.session.get("refresh_token") else None
        ),
        expires_in=expires_in,
        user=AuthenticatedUserSummary.model_validate(profile),
        organizations=orgs,
    )


def verify_user_email(
    db: Session,
    auth_client: SupabaseAuthClient,
    payload: VerifyEmailRequest,
) -> AuthSessionResponse | RegisterResponse:
    result = auth_client.verify_email(
        token_hash=payload.token_hash,
        verification_type=payload.type,
    )
    if not result.user or "id" not in result.user:
        raise AppError("Email verification failed.", status_code=400)

    result.user.setdefault("email_confirmed_at", datetime.now(UTC).isoformat())
    profile = _sync_user_profile(
        db,
        supabase_user=result.user,
        fallback_email=str(result.user.get("email") or ""),
    )
    profile.email_verified = True
    db.commit()
    db.refresh(profile)

    if result.session and result.session.get("access_token"):
        orgs = get_user_organization_summaries(db, user_id=profile.id)
        return AuthSessionResponse(
            access_token=str(result.session["access_token"]),
            refresh_token=(
                str(result.session["refresh_token"])
                if result.session.get("refresh_token")
                else None
            ),
            user=AuthenticatedUserSummary.model_validate(profile),
            organizations=orgs,
        )

    return RegisterResponse(
        user=AuthenticatedUserSummary.model_validate(profile),
        requires_email_verification=False,
        message="Email verified successfully.",
    )


def resend_verification_email(
    auth_client: SupabaseAuthClient,
    payload: ResendVerificationRequest,
) -> None:
    auth_client.resend_verification(
        email=_normalize_email(payload.email),
        redirect_to=payload.redirect_to,
    )


def reset_user_password(
    auth_client: SupabaseAuthClient,
    payload: ResetPasswordRequest,
) -> None:
    auth_client.update_password(
        access_token=payload.access_token,
        new_password=payload.new_password,
    )


def get_me(db: Session, user: UserProfile) -> MeResponse:
    return MeResponse(
        user=AuthenticatedUserSummary.model_validate(user),
        organizations=get_user_organization_summaries(db, user_id=user.id),
    )
