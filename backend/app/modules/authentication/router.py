"""Authentication API endpoints backed by Supabase Auth."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_bearer_token, get_current_user
from app.modules.authentication import service
from app.modules.authentication.schemas import (
    AuthSessionResponse,
    ForgotPasswordRequest,
    LoginRequest,
    MeResponse,
    MessageResponse,
    RefreshSessionRequest,
    RegisterRequest,
    RegisterResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    VerifyEmailRequest,
)
from app.modules.authentication.supabase_client import (
    SupabaseAuthClient,
    get_supabase_auth_client,
)
from app.modules.users.models import UserProfile

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "authentication",
        "status": "active",
        "description": "Supabase Auth JWT verification and session lifecycle.",
    }


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> RegisterResponse:
    return service.register_user(db, auth_client, payload)


@router.post("/login", response_model=AuthSessionResponse)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> AuthSessionResponse:
    return service.login_user(db, auth_client, payload)


@router.post("/refresh", response_model=AuthSessionResponse)
def refresh_session(
    payload: RefreshSessionRequest,
    db: Session = Depends(get_db),
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> AuthSessionResponse:
    return service.refresh_user_session(db, auth_client, payload)


@router.post("/forgot-password", response_model=MessageResponse)
def forgot_password(
    payload: ForgotPasswordRequest,
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> MessageResponse:
    auth_client.recover_password(
        email=payload.email.strip().lower(),
        redirect_to=payload.redirect_to,
    )
    return MessageResponse(
        message="If an account matches that email, a password reset link has been sent."
    )


@router.post("/reset-password", response_model=MessageResponse)
def reset_password(
    payload: ResetPasswordRequest,
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> MessageResponse:
    service.reset_user_password(auth_client, payload)
    return MessageResponse(message="Password updated successfully.")


@router.post("/resend-verification", response_model=MessageResponse)
def resend_verification(
    payload: ResendVerificationRequest,
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> MessageResponse:
    service.resend_verification_email(auth_client, payload)
    return MessageResponse(message="Verification email dispatched.")


@router.post("/verify-email")
def verify_email(
    payload: VerifyEmailRequest,
    db: Session = Depends(get_db),
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> AuthSessionResponse | RegisterResponse:
    return service.verify_user_email(db, auth_client, payload)


@router.post("/logout", response_model=MessageResponse)
def logout(
    token: str = Depends(get_bearer_token),
    auth_client: SupabaseAuthClient = Depends(get_supabase_auth_client),
) -> MessageResponse:
    auth_client.sign_out(access_token=token)
    return MessageResponse(message="Signed out successfully.")


@router.get("/me", response_model=MeResponse)
def get_me(
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeResponse:
    return service.get_me(db, current_user)
