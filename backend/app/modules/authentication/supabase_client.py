"""HTTP client for Supabase Auth (GoTrue) REST API & local development auth fallback."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import jwt
from fastapi import Depends, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, UnauthorizedError


@dataclass(frozen=True)
class SupabaseAuthResult:
    """Normalized response returned by Supabase Auth endpoints."""

    user: dict[str, Any] | None
    session: dict[str, Any] | None


class SupabaseAuthClient:
    """Production client communicating with Supabase GoTrue endpoints over HTTPS."""

    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._transport = transport

    def _ensure_configured(self) -> tuple[str, str]:
        base_url = self.settings.supabase_url.rstrip("/")
        anon_key = self.settings.supabase_anon_key
        if not base_url or not anon_key:
            raise AppError(
                message="Supabase Auth is not configured. Set SUPABASE_URL and SUPABASE_ANON_KEY.",
                code="AUTH_PROVIDER_UNCONFIGURED",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return base_url, anon_key

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        bearer_token: str | None = None,
    ) -> dict[str, Any]:
        base_url, anon_key = self._ensure_configured()
        headers = {
            "apikey": anon_key,
            "Content-Type": "application/json",
        }
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"

        url = f"{base_url}/auth/v1{path}"
        try:
            with httpx.Client(timeout=15.0, transport=self._transport) as client:
                response = client.request(
                    method=method,
                    url=url,
                    headers=headers,
                    json=json_body,
                    params=params,
                )
        except httpx.HTTPError as exc:
            raise AppError(
                message="Authentication provider request failed.",
                code="AUTH_PROVIDER_UNAVAILABLE",
                status_code=status.HTTP_502_BAD_GATEWAY,
            ) from exc

        payload: dict[str, Any] = {}
        if response.content:
            try:
                parsed = response.json()
                if isinstance(parsed, dict):
                    payload = parsed
            except ValueError:
                payload = {}

        if response.status_code >= 400:
            error_message = str(
                payload.get("msg")
                or payload.get("error_description")
                or payload.get("message")
                or payload.get("error")
                or "Authentication request rejected."
            )
            error_code = str(payload.get("error_code") or "AUTH_ERROR").upper()
            if response.status_code == 401:
                raise UnauthorizedError(error_message)
            raise AppError(
                message=error_message,
                code=error_code,
                status_code=response.status_code,
            )

        return payload

    def sign_up(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        email_redirect_to: str | None = None,
    ) -> SupabaseAuthResult:
        body: dict[str, Any] = {
            "email": email,
            "password": password,
            "data": {"full_name": full_name},
        }
        if email_redirect_to:
            body["email_redirect_to"] = email_redirect_to
        data = self._request("POST", "/signup", json_body=body)
        raw_user = data.get("user")
        user: dict[str, Any] | None = raw_user if isinstance(raw_user, dict) else data
        session = (
            data.get("session")
            if isinstance(data.get("session"), dict)
            else (data if "access_token" in data else None)
        )
        return SupabaseAuthResult(
            user=user if isinstance(user, dict) and "id" in user else None,
            session=session,
        )

    def sign_in_with_password(self, *, email: str, password: str) -> SupabaseAuthResult:
        data = self._request(
            "POST",
            "/token",
            params={"grant_type": "password"},
            json_body={"email": email, "password": password},
        )
        user = data.get("user") if isinstance(data.get("user"), dict) else None
        return SupabaseAuthResult(user=user, session=data)

    def refresh_session(self, *, refresh_token: str) -> SupabaseAuthResult:
        data = self._request(
            "POST",
            "/token",
            params={"grant_type": "refresh_token"},
            json_body={"refresh_token": refresh_token},
        )
        user = data.get("user") if isinstance(data.get("user"), dict) else None
        return SupabaseAuthResult(user=user, session=data)

    def recover_password(self, *, email: str, redirect_to: str | None = None) -> None:
        body: dict[str, Any] = {"email": email}
        if redirect_to:
            body["redirect_to"] = redirect_to
        self._request("POST", "/recover", json_body=body)

    def resend_verification(self, *, email: str, redirect_to: str | None = None) -> None:
        body: dict[str, Any] = {"type": "signup", "email": email}
        if redirect_to:
            body["email_redirect_to"] = redirect_to
        self._request("POST", "/resend", json_body=body)

    def verify_email(
        self, *, token_hash: str, verification_type: str = "signup"
    ) -> SupabaseAuthResult:
        data = self._request(
            "POST",
            "/verify",
            json_body={"token_hash": token_hash, "type": verification_type},
        )
        user = data.get("user") if isinstance(data.get("user"), dict) else None
        session = data if "access_token" in data else None
        return SupabaseAuthResult(user=user, session=session)

    def update_password(self, *, access_token: str, new_password: str) -> dict[str, Any]:
        return self._request(
            "PUT",
            "/user",
            bearer_token=access_token,
            json_body={"password": new_password},
        )

    def sign_out(self, *, access_token: str) -> None:
        self._request("POST", "/logout", bearer_token=access_token)


class LocalDevAuthClient(SupabaseAuthClient):
    """Offline development/test auth store issuing signed HS256 JWTs for local testing only."""

    def __init__(
        self,
        settings: Settings | None = None,
        store_path: Path | None = None,
        db: Session | None = None,
    ) -> None:
        super().__init__(settings=settings)
        if self.settings.environment not in ("development", "test"):
            raise AppError(
                "LocalDevAuthClient is strictly restricted to development/test environments.",
                code="FORBIDDEN_AUTH_MODE",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        if not self.settings.supabase_jwt_secret:
            raise AppError(
                "Set SUPABASE_JWT_SECRET (min 32 chars) to sign local development JWTs.",
                code="JWT_SECRET_MISSING",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        self.db = db
        base_dir = Path(self.settings.document_storage_dir).resolve().parent
        self.store_path = store_path or (base_dir / "local_dev_users.json")

    def _ensure_db_table(self) -> None:
        if self.db is None:
            return
        self.db.execute(
            text(
                "CREATE TABLE IF NOT EXISTS local_dev_auth_users ("
                "email VARCHAR(320) PRIMARY KEY, "
                "salt VARCHAR(64) NOT NULL, "
                "password_hash VARCHAR(256) NOT NULL, "
                "user_json TEXT NOT NULL, "
                "updated_at VARCHAR(64) NOT NULL"
                ")"
            )
        )
        self.db.flush()

    def _load_file_users(self) -> dict[str, dict[str, Any]]:
        if not self.store_path.exists():
            return {}
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            return dict(raw) if isinstance(raw, dict) else {}
        except ValueError:
            return {}

    def _load_users(self) -> dict[str, dict[str, Any]]:
        if self.db is None:
            return self._load_file_users()

        self._ensure_db_table()
        rows = self.db.execute(
            text("SELECT email, salt, password_hash, user_json FROM local_dev_auth_users")
        ).all()
        users: dict[str, dict[str, Any]] = {}
        for email_val, salt_val, hash_val, user_json_val in rows:
            users[str(email_val).lower()] = {
                "salt": str(salt_val),
                "password_hash": str(hash_val),
                "user": json.loads(str(user_json_val)),
            }

        # Migrate any legacy file-based local dev accounts into the database automatically
        file_users = self._load_file_users()
        migrated = False
        for email_key, entry in file_users.items():
            norm = str(email_key).strip().lower()
            if norm not in users and isinstance(entry, dict) and "password_hash" in entry:
                users[norm] = entry
                self._upsert_db_user(norm, entry)
                migrated = True
        if migrated:
            self.db.commit()
        return users

    def _upsert_db_user(self, email_key: str, entry: dict[str, Any]) -> None:
        if self.db is None:
            return
        now_iso = datetime.now(UTC).isoformat()
        user_json = json.dumps(entry["user"])
        existing = self.db.execute(
            text("SELECT 1 FROM local_dev_auth_users WHERE email = :email"),
            {"email": email_key},
        ).first()
        params = {
            "email": email_key,
            "salt": str(entry["salt"]),
            "password_hash": str(entry["password_hash"]),
            "user_json": user_json,
            "updated_at": now_iso,
        }
        if existing is None:
            self.db.execute(
                text(
                    "INSERT INTO local_dev_auth_users "
                    "(email, salt, password_hash, user_json, updated_at) "
                    "VALUES (:email, :salt, :password_hash, :user_json, :updated_at)"
                ),
                params,
            )
        else:
            self.db.execute(
                text(
                    "UPDATE local_dev_auth_users "
                    "SET salt = :salt, password_hash = :password_hash, "
                    "user_json = :user_json, updated_at = :updated_at "
                    "WHERE email = :email"
                ),
                params,
            )

    def _save_users(self, users: dict[str, dict[str, Any]]) -> None:
        if self.db is not None:
            self._ensure_db_table()
            for email_key, entry in users.items():
                self._upsert_db_user(str(email_key).strip().lower(), entry)
            self.db.commit()
            return
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(json.dumps(users, indent=2), encoding="utf-8")

    @staticmethod
    def _hash_password(password: str, salt_hex: str) -> str:
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 100_000
        )
        return digest.hex()

    def _mint_session(self, user_obj: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(UTC)
        payload = {
            "sub": user_obj["id"],
            "email": user_obj["email"],
            "aud": "authenticated",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(hours=8)).timestamp()),
            "email_confirmed_at": user_obj.get("email_confirmed_at"),
            "user_metadata": user_obj.get("user_metadata", {}),
        }
        access = jwt.encode(payload, self.settings.supabase_jwt_secret, algorithm="HS256")
        return {
            "access_token": access,
            "refresh_token": f"local-refresh:{user_obj['email']}",
            "expires_in": 28_800,
            "user": user_obj,
        }

    def sign_up(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        email_redirect_to: str | None = None,
    ) -> SupabaseAuthResult:
        _ = email_redirect_to
        normalized = email.strip().lower()
        users = self._load_users()
        if normalized in users:
            raise AppError("User already registered.", code="USER_ALREADY_EXISTS", status_code=422)

        salt_hex = secrets.token_hex(16)
        now_iso = datetime.now(UTC).isoformat()
        user_obj = {
            "id": str(uuid.uuid4()),
            "email": normalized,
            "email_confirmed_at": now_iso,
            "user_metadata": {"full_name": full_name, "email_verified": True},
        }
        users[normalized] = {
            "user": user_obj,
            "salt": salt_hex,
            "password_hash": self._hash_password(password, salt_hex),
        }
        self._save_users(users)
        return SupabaseAuthResult(user=user_obj, session=self._mint_session(user_obj))

    def sign_in_with_password(self, *, email: str, password: str) -> SupabaseAuthResult:
        normalized = email.strip().lower()
        users = self._load_users()
        entry = users.get(normalized)
        if not entry:
            raise UnauthorizedError("Invalid email or password.")
        expected = str(entry["password_hash"])
        actual = self._hash_password(password, str(entry["salt"]))
        if not hmac.compare_digest(expected, actual):
            raise UnauthorizedError("Invalid email or password.")
        user_obj = dict(entry["user"])
        return SupabaseAuthResult(user=user_obj, session=self._mint_session(user_obj))

    def refresh_session(self, *, refresh_token: str) -> SupabaseAuthResult:
        if not refresh_token.startswith("local-refresh:"):
            raise UnauthorizedError("Invalid refresh token.")
        email = refresh_token.removeprefix("local-refresh:").strip().lower()
        entry = self._load_users().get(email)
        if not entry:
            raise UnauthorizedError("Session user not found.")
        user_obj = dict(entry["user"])
        return SupabaseAuthResult(user=user_obj, session=self._mint_session(user_obj))

    def recover_password(self, *, email: str, redirect_to: str | None = None) -> None:
        _ = (email, redirect_to)

    def resend_verification(self, *, email: str, redirect_to: str | None = None) -> None:
        _ = (email, redirect_to)

    def verify_email(
        self, *, token_hash: str, verification_type: str = "signup"
    ) -> SupabaseAuthResult:
        _ = verification_type
        email = token_hash.removeprefix("verify:").strip().lower()
        entry = self._load_users().get(email)
        if not entry:
            raise UnauthorizedError("Invalid verification token.")
        user_obj = dict(entry["user"])
        return SupabaseAuthResult(user=user_obj, session=self._mint_session(user_obj))

    def update_password(self, *, access_token: str, new_password: str) -> dict[str, Any]:
        claims = jwt.decode(
            access_token,
            self.settings.supabase_jwt_secret,
            algorithms=["HS256"],
            options={"verify_aud": False},
        )
        email = str(claims.get("email", "")).lower()
        users = self._load_users()
        entry = users.get(email)
        if not entry:
            raise UnauthorizedError("User not found.")
        salt_hex = secrets.token_hex(16)
        entry["salt"] = salt_hex
        entry["password_hash"] = self._hash_password(new_password, salt_hex)
        self._save_users(users)
        return dict(entry["user"])

    def sign_out(self, *, access_token: str) -> None:
        _ = access_token


def get_supabase_auth_client(db: Session = Depends(get_db)) -> SupabaseAuthClient:
    """FastAPI dependency returning Supabase GoTrue or strictly dev-only LocalDevAuthClient."""
    settings = get_settings()
    if settings.local_dev_auth and settings.environment in ("development", "test"):
        return LocalDevAuthClient(settings=settings, db=db)
    return SupabaseAuthClient(settings=settings)
