"""Comprehensive tests for Supabase Auth flow, multi-org/company RBAC, and tenant isolation."""

from __future__ import annotations

import json
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.core.security import Permission, Role
from app.db import models  # noqa: F401
from app.main import create_app
from app.modules.authentication.supabase_client import (
    SupabaseAuthClient,
    get_supabase_auth_client,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

TEST_JWT_SECRET = "test-supabase-jwt-secret-at-least-32-bytes"


def _mint_jwt(
    *,
    sub: str,
    email: str,
    expires_delta: timedelta = timedelta(hours=1),
) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": sub,
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
        "user_metadata": {"email_verified": True},
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class InMemoryGoTrueTransport(httpx.BaseTransport):
    """Simulates Supabase GoTrue HTTP responses for integration testing."""

    def __init__(self) -> None:
        self.users_by_email: dict[str, dict[str, object]] = {}
        self.passwords_by_email: dict[str, str] = {}
        self.recovery_emails: list[str] = []
        self.resend_emails: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else {}

        if path.endswith("/auth/v1/signup"):
            email = str(body["email"]).lower()
            if email in self.users_by_email:
                return httpx.Response(422, json={"msg": "User already registered"})
            supa_id = str(uuid.uuid4())
            user_obj = {
                "id": supa_id,
                "email": email,
                "user_metadata": body.get("data", {}),
                "email_confirmed_at": None,
            }
            self.users_by_email[email] = user_obj
            self.passwords_by_email[email] = str(body["password"])
            return httpx.Response(200, json={"user": user_obj, "session": None})

        if path.endswith("/auth/v1/verify"):
            token_hash = str(body.get("token_hash", ""))
            # Token format in test: "verify:<email>"
            if not token_hash.startswith("verify:"):
                return httpx.Response(400, json={"msg": "Invalid verification token"})
            email = token_hash.removeprefix("verify:").lower()
            user_obj = self.users_by_email.get(email)
            if not user_obj:
                return httpx.Response(404, json={"msg": "User not found"})
            user_obj["email_confirmed_at"] = datetime.now(UTC).isoformat()
            token = _mint_jwt(sub=str(user_obj["id"]), email=email)
            return httpx.Response(
                200,
                json={
                    "access_token": token,
                    "refresh_token": f"refresh:{email}",
                    "expires_in": 3600,
                    "user": user_obj,
                },
            )

        if path.endswith("/auth/v1/token"):
            grant_type = request.url.params.get("grant_type")
            if grant_type == "password":
                email = str(body.get("email", "")).lower()
                password = str(body.get("password", ""))
                user_obj = self.users_by_email.get(email)
                if not user_obj or self.passwords_by_email.get(email) != password:
                    return httpx.Response(
                        400, json={"error_description": "Invalid login credentials"}
                    )
                if not user_obj.get("email_confirmed_at"):
                    return httpx.Response(400, json={"msg": "Email not confirmed"})
                token = _mint_jwt(sub=str(user_obj["id"]), email=email)
                return httpx.Response(
                    200,
                    json={
                        "access_token": token,
                        "refresh_token": f"refresh:{email}",
                        "expires_in": 3600,
                        "user": user_obj,
                    },
                )
            if grant_type == "refresh_token":
                refresh = str(body.get("refresh_token", ""))
                if not refresh.startswith("refresh:"):
                    return httpx.Response(401, json={"msg": "Invalid refresh token"})
                email = refresh.removeprefix("refresh:")
                user_obj = self.users_by_email[email]
                token = _mint_jwt(sub=str(user_obj["id"]), email=email)
                return httpx.Response(
                    200,
                    json={
                        "access_token": token,
                        "refresh_token": refresh,
                        "expires_in": 3600,
                        "user": user_obj,
                    },
                )

        if path.endswith("/auth/v1/recover"):
            self.recovery_emails.append(str(body["email"]).lower())
            return httpx.Response(200, json={})

        if path.endswith("/auth/v1/resend"):
            self.resend_emails.append(str(body["email"]).lower())
            return httpx.Response(200, json={})

        if path.endswith("/auth/v1/user") and request.method == "PUT":
            auth_header = request.headers.get("Authorization", "")
            token = auth_header.removeprefix("Bearer ").strip()
            claims = jwt.decode(
                token,
                TEST_JWT_SECRET,
                algorithms=["HS256"],
                options={"verify_aud": False},
            )
            email = str(claims["email"]).lower()
            self.passwords_by_email[email] = str(body["password"])
            return httpx.Response(200, json=self.users_by_email[email])

        if path.endswith("/auth/v1/logout"):
            return httpx.Response(204)

        return httpx.Response(404, json={"msg": f"Unhandled path {path}"})


@pytest.fixture()
def auth_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, InMemoryGoTrueTransport], None, None]:
    db_file = tmp_path / "auth_rbac.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()

    transport = InMemoryGoTrueTransport()
    test_settings = Settings(
        environment="test",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-key-test",
        supabase_jwt_secret=TEST_JWT_SECRET,
    )

    app = create_app()

    def _override_db() -> Generator[Session, None, None]:
        db = session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_supabase_auth_client] = lambda: SupabaseAuthClient(
        settings=test_settings, transport=transport
    )

    with TestClient(app) as client:
        yield client, transport

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _register_verify_login(
    client: TestClient,
    *,
    full_name: str,
    email: str,
    password: str = "StrongPass#2026",
) -> dict[str, object]:
    reg = client.post(
        "/api/v1/auth/register",
        json={"full_name": full_name, "email": email, "password": password},
    )
    assert reg.status_code == 201, reg.text
    assert reg.json()["requires_email_verification"] is True

    # Unverified login must fail
    unverified_login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert unverified_login.status_code == 400

    # Verify email then log in
    verify = client.post(
        "/api/v1/auth/verify-email",
        json={"token_hash": f"verify:{email}", "type": "signup"},
    )
    assert verify.status_code == 200, verify.text

    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return dict(login.json())


def test_registration_verification_login_and_password_reset(
    auth_env: tuple[TestClient, InMemoryGoTrueTransport],
) -> None:
    client, transport = auth_env
    session = _register_verify_login(
        client,
        full_name="Priya Sharma",
        email="priya@finpilot.example",
        password="InitialPassword#1",
    )
    token = str(session["access_token"])

    # Profile fetch & update
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["user"]["email_verified"] is True

    updated = client.patch(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {token}"},
        json={"job_title": "Chief Financial Officer", "phone": "+91-9876543210"},
    )
    assert updated.status_code == 200
    assert updated.json()["job_title"] == "Chief Financial Officer"

    # Resend verification & forgot/reset password
    resend = client.post(
        "/api/v1/auth/resend-verification",
        json={"email": "priya@finpilot.example"},
    )
    assert resend.status_code == 200
    assert "priya@finpilot.example" in transport.resend_emails

    forgot = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "priya@finpilot.example"},
    )
    assert forgot.status_code == 200
    assert "priya@finpilot.example" in transport.recovery_emails

    reset = client.post(
        "/api/v1/auth/reset-password",
        json={"access_token": token, "new_password": "NewPassword#2026"},
    )
    assert reset.status_code == 200

    relogin = client.post(
        "/api/v1/auth/login",
        json={"email": "priya@finpilot.example", "password": "NewPassword#2026"},
    )
    assert relogin.status_code == 200


def test_organization_companies_invitations_and_multi_org_membership(
    auth_env: tuple[TestClient, InMemoryGoTrueTransport],
) -> None:
    client, _ = auth_env
    owner_session = _register_verify_login(
        client, full_name="Owner One", email="owner@alpha.example"
    )
    owner_token = str(owner_session["access_token"])
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # Create two organizations for the same user
    org1 = client.post(
        "/api/v1/organizations",
        headers=owner_headers,
        json={"name": "Alpha Manufacturing", "base_currency": "INR"},
    )
    org2 = client.post(
        "/api/v1/organizations",
        headers=owner_headers,
        json={"name": "Alpha Trading", "base_currency": "USD", "country": "US"},
    )
    assert org1.status_code == 201
    assert org2.status_code == 201
    org1_id = org1.json()["id"]

    my_orgs = client.get("/api/v1/organizations", headers=owner_headers)
    assert my_orgs.status_code == 200
    assert len(my_orgs.json()) == 2

    # Create multiple companies inside org1
    org1_headers = {**owner_headers, "X-Organization-ID": org1_id}
    comp1 = client.post(
        "/api/v1/organizations/current/companies",
        headers=org1_headers,
        json={
            "name": "Alpha India Pvt Ltd",
            "legal_name": "Alpha India Private Limited",
            "code": "ALPHA-IN",
            "tax_id": "27AAACA1234A1Z5",
            "is_default": True,
        },
    )
    comp2 = client.post(
        "/api/v1/organizations/current/companies",
        headers=org1_headers,
        json={
            "name": "Alpha Exports LLP",
            "legal_name": "Alpha Exports LLP",
            "code": "ALPHA-EXP",
            "settings": {"invoice_prefix": "EXP", "require_maker_checker": True},
        },
    )
    assert comp1.status_code == 201
    assert comp2.status_code == 201
    assert comp2.json()["settings"]["invoice_prefix"] == "EXP"

    # Invite an accountant to org1
    invite = client.post(
        "/api/v1/users/invitations",
        headers=org1_headers,
        json={"email": "accountant@alpha.example", "role": "accountant"},
    )
    assert invite.status_code == 201
    invite_token = invite.json()["invite_token"]

    # Register & login invited user, then accept invitation
    acct_session = _register_verify_login(
        client, full_name="Ravi Accountant", email="accountant@alpha.example"
    )
    acct_token = str(acct_session["access_token"])

    # Wrong user cannot accept another user's invitation
    wrong_user_session = _register_verify_login(
        client, full_name="Stranger", email="stranger@other.example"
    )
    wrong_accept = client.post(
        "/api/v1/users/invitations/accept",
        headers={"Authorization": f"Bearer {wrong_user_session['access_token']}"},
        json={"token": invite_token},
    )
    assert wrong_accept.status_code == 403

    accept = client.post(
        "/api/v1/users/invitations/accept",
        headers={"Authorization": f"Bearer {acct_token}"},
        json={"token": invite_token},
    )
    assert accept.status_code == 200
    assert accept.json()["organization_id"] == org1_id
    assert accept.json()["role"] == "accountant"


def test_role_permissions_and_dynamic_matrix_updates(
    auth_env: tuple[TestClient, InMemoryGoTrueTransport],
) -> None:
    client, _ = auth_env
    owner_session = _register_verify_login(client, full_name="Owner", email="owner@rbac.example")
    owner_headers = {"Authorization": f"Bearer {owner_session['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations",
        headers=owner_headers,
        json={"name": "RBAC Corp"},
    ).json()["id"]
    owner_org_headers = {**owner_headers, "X-Organization-ID": org_id}

    # Invite a Read Only user and a Checker user
    ro_invite = client.post(
        "/api/v1/users/invitations",
        headers=owner_org_headers,
        json={"email": "ro@rbac.example", "role": "read_only"},
    ).json()["invite_token"]
    checker_invite = client.post(
        "/api/v1/users/invitations",
        headers=owner_org_headers,
        json={"email": "checker@rbac.example", "role": "checker"},
    ).json()["invite_token"]

    ro_token = str(
        _register_verify_login(client, full_name="RO User", email="ro@rbac.example")["access_token"]
    )
    checker_token = str(
        _register_verify_login(client, full_name="Checker User", email="checker@rbac.example")[
            "access_token"
        ]
    )

    assert (
        client.post(
            "/api/v1/users/invitations/accept",
            headers={"Authorization": f"Bearer {ro_token}"},
            json={"token": ro_invite},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/users/invitations/accept",
            headers={"Authorization": f"Bearer {checker_token}"},
            json={"token": checker_invite},
        ).status_code
        == 200
    )

    ro_headers = {"Authorization": f"Bearer {ro_token}", "X-Organization-ID": org_id}
    checker_headers = {"Authorization": f"Bearer {checker_token}", "X-Organization-ID": org_id}

    # Read Only can view invoices & reports, cannot create/approve/post/manage
    assert client.get("/api/v1/accounting/invoices", headers=ro_headers).status_code == 200
    assert client.get("/api/v1/reporting/financial-summary", headers=ro_headers).status_code == 200
    assert client.post("/api/v1/accounting/invoices", headers=ro_headers).status_code == 403
    assert (
        client.post("/api/v1/accounting/invoices/1/approve", headers=ro_headers).status_code == 403
    )
    assert client.post("/api/v1/accounting/vouchers/post", headers=ro_headers).status_code == 403
    assert client.put("/api/v1/integrations/settings", headers=ro_headers).status_code == 403
    assert client.get("/api/v1/users/invitations", headers=ro_headers).status_code == 403

    # Checker can approve invoices and post vouchers, cannot manage users or org settings
    assert (
        client.post("/api/v1/accounting/invoices/1/approve", headers=checker_headers).status_code
        == 200
    )
    assert (
        client.post("/api/v1/accounting/vouchers/post", headers=checker_headers).status_code == 200
    )
    assert (
        client.patch(
            "/api/v1/organizations/current",
            headers=checker_headers,
            json={"name": "Hijacked"},
        ).status_code
        == 403
    )

    # Owner dynamically grants invoices:create to reviewer, or updates read_only permissions
    update_perm = client.put(
        f"/api/v1/users/roles/{Role.READ_ONLY.value}/permissions",
        headers=owner_org_headers,
        json={
            "granted_permissions": [
                Permission.INVOICES_VIEW.value,
                Permission.REPORTS_VIEW.value,
                Permission.INVOICES_CREATE.value,
            ]
        },
    )
    assert update_perm.status_code == 200
    assert client.post("/api/v1/accounting/invoices", headers=ro_headers).status_code == 200


def test_cross_tenant_isolation_between_two_organizations(
    auth_env: tuple[TestClient, InMemoryGoTrueTransport],
) -> None:
    client, _ = auth_env

    # Simulate Organization A and Organization B with separate owners
    session_a = _register_verify_login(client, full_name="Alice A", email="alice@orga.example")
    session_b = _register_verify_login(client, full_name="Bob B", email="bob@orgb.example")
    token_a = str(session_a["access_token"])
    token_b = str(session_b["access_token"])

    org_a = client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"name": "Org Alpha Ltd"},
    ).json()
    org_b = client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {token_b}"},
        json={"name": "Org Beta Ltd"},
    ).json()

    headers_a = {"Authorization": f"Bearer {token_a}", "X-Organization-ID": org_a["id"]}
    headers_b = {"Authorization": f"Bearer {token_b}", "X-Organization-ID": org_b["id"]}

    company_a = client.post(
        "/api/v1/organizations/current/companies",
        headers=headers_a,
        json={"name": "Alpha Entity", "legal_name": "Alpha Entity Ltd", "code": "ALP1"},
    ).json()
    company_b = client.post(
        "/api/v1/organizations/current/companies",
        headers=headers_b,
        json={"name": "Beta Entity", "legal_name": "Beta Entity Ltd", "code": "BET1"},
    ).json()

    # 1. Alice cannot send Bob's X-Organization-ID
    cross_org_header = client.get(
        "/api/v1/organizations/current/companies",
        headers={"Authorization": f"Bearer {token_a}", "X-Organization-ID": org_b["id"]},
    )
    assert cross_org_header.status_code == 403

    # 2. Bob cannot send Alice's X-Organization-ID
    cross_org_header_b = client.get(
        "/api/v1/users/members",
        headers={"Authorization": f"Bearer {token_b}", "X-Organization-ID": org_a["id"]},
    )
    assert cross_org_header_b.status_code == 403

    # 3. Alice using her own X-Organization-ID cannot fetch/modify Bob's company_id
    assert (
        client.get(
            f"/api/v1/organizations/current/companies/{company_b['id']}",
            headers=headers_a,
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/organizations/current/companies/{company_b['id']}/settings",
            headers=headers_a,
            json={"invoice_prefix": "HACK"},
        ).status_code
        == 404
    )

    # 4. Bob's company list contains only Beta Entity, never Alpha Entity
    list_b = client.get("/api/v1/organizations/current/companies", headers=headers_b).json()
    assert [c["id"] for c in list_b] == [company_b["id"]]
    assert company_a["id"] not in [c["id"] for c in list_b]


def test_unauthorized_and_expired_sessions_are_rejected(
    auth_env: tuple[TestClient, InMemoryGoTrueTransport],
) -> None:
    client, _ = auth_env
    session = _register_verify_login(client, full_name="Expired User", email="exp@finpilot.example")
    valid_token = str(session["access_token"])
    sub = str(session["user"]["supabase_user_id"])

    # Missing Bearer token
    assert client.get("/api/v1/auth/me").status_code == 401
    # Missing X-Organization-ID
    assert (
        client.get(
            "/api/v1/organizations/current",
            headers={"Authorization": f"Bearer {valid_token}"},
        ).status_code
        == 401
    )

    # Expired JWT token
    expired_token = _mint_jwt(
        sub=sub,
        email="exp@finpilot.example",
        expires_delta=timedelta(minutes=-5),
    )
    expired_resp = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_resp.status_code == 401
    assert expired_resp.json()["code"] == "UNAUTHORIZED"

    # Refresh token issues valid new session
    refreshed = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": session["refresh_token"]},
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["access_token"]


def test_all_roles_permissions_rls_guc_and_fail_closed_auth(
    auth_env: tuple[TestClient, InMemoryGoTrueTransport],
) -> None:
    from unittest.mock import MagicMock

    from app.core.database import set_rls_context

    client, _ = auth_env
    owner_session = _register_verify_login(
        client, full_name="Matrix Owner", email="matrix@finpilot.example"
    )
    owner_headers = {"Authorization": f"Bearer {owner_session['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations",
        headers=owner_headers,
        json={"name": "Matrix Org"},
    ).json()["id"]
    org_headers = {**owner_headers, "X-Organization-ID": org_id}

    # Verify all 8 roles and 9 permissions exist in the seeded matrix
    matrix = client.get("/api/v1/users/roles/permissions", headers=org_headers)
    assert matrix.status_code == 200
    roles_returned = {item["role"] for item in matrix.json()}
    assert roles_returned == {role.value for role in Role}
    for item in matrix.json():
        perms_returned = {entry["permission"] for entry in item["permissions"]}
        assert perms_returned == {perm.value for perm in Permission}

    # Verify revoked invitation cannot be accepted
    inv = client.post(
        "/api/v1/users/invitations",
        headers=org_headers,
        json={"email": "revoked@finpilot.example", "role": "employee"},
    ).json()
    revoke_res = client.delete(
        f"/api/v1/users/invitations/{inv['id']}",
        headers=org_headers,
    )
    assert revoke_res.status_code == 204
    revoked_session = _register_verify_login(
        client, full_name="Revoked User", email="revoked@finpilot.example"
    )
    accept_revoked = client.post(
        "/api/v1/users/invitations/accept",
        headers={"Authorization": f"Bearer {revoked_session['access_token']}"},
        json={"token": inv["invite_token"]},
    )
    assert accept_revoked.status_code == 409

    # Verify PostgreSQL RLS GUC helper executes set_config when dialect is postgresql
    mock_db = MagicMock()
    mock_db.get_bind.return_value.dialect.name = "postgresql"
    set_rls_context(mock_db, user_id=uuid.uuid4(), organization_id=uuid.uuid4())
    assert mock_db.execute.call_count == 2

    # Verify production SupabaseAuthClient fails closed (503) when unconfigured
    unconfigured = SupabaseAuthClient(
        settings=Settings(environment="production", supabase_url="", supabase_anon_key="")
    )
    with pytest.raises(Exception) as exc_info:
        unconfigured.sign_in_with_password(email="a@b.com", password="password")
    assert getattr(exc_info.value, "status_code", None) == 503
