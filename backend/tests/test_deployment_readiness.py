"""Deployment configuration, Supabase storage, pooling, monitoring, and health checks tests."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from app.core.config import Settings
from app.core.monitoring import report_exception
from app.core.storage import SupabaseStorageClient, get_storage_client, sanitize_object_key
from app.modules.authentication.supabase_client import LocalDevAuthClient
from fastapi.testclient import TestClient


def test_database_url_normalization_handles_postgres_schemes() -> None:
    s1 = Settings(database_url="postgres://user:pass@db.supabase.co:5432/postgres")
    s2 = Settings(database_url="postgresql://user:pass@aws.pooler.supabase.com:6543/postgres")
    assert s1.database_url.startswith("postgresql+psycopg://")
    assert s2.database_url.startswith("postgresql+psycopg://")


def test_production_readiness_audit_enforces_strict_security_gates() -> None:
    bad_prod = Settings(
        _env_file=None,
        environment="production",
        debug=True,
        allow_dev_self_approval=True,
        database_url="sqlite:///./ephemeral.db",
        cors_origins=["http://localhost:3000", "*"],
        supabase_url="http://insecure.supabase.co",
        supabase_anon_key="your-supabase-anon-key",
        supabase_service_role_key="",
        supabase_jwt_secret="short",
        storage_backend="local",
        sentry_dsn="",
        error_webhook_url="",
    )
    issues = bad_prod.audit_production_readiness()
    assert len(issues) >= 7
    assert any("DEBUG" in i for i in issues)
    assert any("ALLOW_DEV_SELF_APPROVAL" in i for i in issues)
    assert any("SQLite" in i for i in issues)
    assert any("CORS_ORIGINS" in i for i in issues)
    assert any("SUPABASE_URL" in i for i in issues)
    assert any("Ephemeral local" in i for i in issues)
    assert any("SENTRY_DSN" in i for i in issues)

    good_prod = Settings(
        _env_file=None,
        environment="production",
        debug=False,
        database_url="postgresql://postgres.ref:strongsecret@pooler.supabase.com:6543/postgres?sslmode=require",
        db_use_null_pool=True,
        cors_origins=["https://finpilot-ai.vercel.app"],
        supabase_url="https://abcdefgh.supabase.co",
        supabase_anon_key="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.real_anon_key_payload",
        supabase_service_role_key="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.real_service_role_key",
        supabase_jwt_secret="super-strong-jwt-secret-key-at-least-32-chars",
        supabase_storage_bucket="finpilot-documents",
        storage_backend="supabase",
        sentry_dsn="https://pubkey@o12345.ingest.sentry.io/67890",
    )
    assert good_prod.audit_production_readiness() == []
    assert good_prod.resolved_storage_backend == "supabase"


def test_production_forbids_ephemeral_local_storage_client() -> None:
    prod_local = Settings(environment="production", storage_backend="local")
    with pytest.raises(Exception, match="Local ephemeral disk storage is blocked"):
        get_storage_client(prod_local)


def test_supabase_storage_client_upload_download_health_and_key_sanitization() -> None:
    objects: dict[str, bytes] = {}

    class _FakeSupabaseStorageTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.startswith("/storage/v1/bucket/"):
                return httpx.Response(200, json={"id": "finpilot-documents", "public": False})
            if path.startswith("/storage/v1/object/authenticated/"):
                key = path.removeprefix("/storage/v1/object/authenticated/finpilot-documents/")
                if key not in objects:
                    return httpx.Response(404, json={"error": "not_found"})
                return httpx.Response(200, content=objects[key])
            if path.startswith("/storage/v1/object/"):
                key = path.removeprefix("/storage/v1/object/finpilot-documents/")
                objects[key] = request.content
                return httpx.Response(200, json={"Key": key})
            return httpx.Response(404)

    client = SupabaseStorageClient(
        supabase_url="https://proj.supabase.co",
        service_role_key="srv-key",
        bucket="finpilot-documents",
        transport=_FakeSupabaseStorageTransport(),
    )

    clean_key = sanitize_object_key("../../org-123/inv 01.pdf")
    assert ".." not in clean_key
    stored = client.put_bytes(
        object_path="org-123/inv_01.pdf", content=b"%PDF-1.4\nhello", content_type="application/pdf"
    )
    assert stored == "org-123/inv_01.pdf"
    assert client.get_bytes(object_path=stored) == b"%PDF-1.4\nhello"
    ok, detail = client.check_health()
    assert ok is True
    assert "finpilot-documents" in detail


def test_error_monitoring_dispatches_sentry_and_webhook_without_throwing() -> None:
    captured: list[tuple[str, bytes]] = []

    class _FakeMonitoringTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            captured.append((str(request.url), request.content))
            return httpx.Response(200, json={"ok": True})

    settings = Settings(
        environment="production",
        sentry_dsn="https://public123@o999.ingest.sentry.io/42",
        error_webhook_url="https://hooks.example.invalid/errors",
    )
    sent = report_exception(
        RuntimeError("Synthetic unhandled exception"),
        path="/api/v1/test",
        method="POST",
        settings=settings,
        transport=_FakeMonitoringTransport(),
    )
    assert sent is True
    assert len(captured) == 2
    assert "/api/42/envelope/" in captured[0][0]
    webhook_body = json.loads(captured[1][1].decode("utf-8"))
    assert webhook_body["error_type"] == "RuntimeError"


def test_health_ready_and_startup_endpoints_and_no_frontend_secret_exposure(
    client: TestClient,
) -> None:
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert "uptime_seconds" in h.json()

    r = client.get("/health/ready")
    assert r.status_code == 200
    assert r.json()["database"] == "connected"
    assert r.json()["storage"] == "local_disk"

    # Security guardrail: frontend code must NEVER reference service role key or DB URL.
    frontend_src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    for ts_file in frontend_src.rglob("*.ts*"):
        text = ts_file.read_text(encoding="utf-8")
        assert "SUPABASE_SERVICE_ROLE_KEY" not in text
        assert "DATABASE_URL" not in text


def test_local_dev_auth_client_works_in_dev_and_blocks_in_production(tmp_path: Path) -> None:
    dev_settings = Settings(
        environment="development",
        local_dev_auth=True,
        supabase_jwt_secret="local-dev-secret-at-least-32-chars-long",
    )
    auth = LocalDevAuthClient(settings=dev_settings, store_path=tmp_path / "users.json")
    up = auth.sign_up(email="local@test.dev", password="Password123!", full_name="Local Tester")
    assert up.user is not None
    assert up.session is not None and "access_token" in up.session

    login = auth.sign_in_with_password(email="local@test.dev", password="Password123!")
    assert login.session is not None

    refreshed = auth.refresh_session(refresh_token=str(login.session["refresh_token"]))
    assert refreshed.session is not None

    prod_settings = Settings(
        environment="production",
        local_dev_auth=True,
        supabase_jwt_secret="local-dev-secret-at-least-32-chars-long",
    )
    assert any("LOCAL_DEV_AUTH" in i for i in prod_settings.audit_production_readiness())
    with pytest.raises(Exception, match="strictly restricted"):
        LocalDevAuthClient(settings=prod_settings, store_path=tmp_path / "prod_users.json")


def test_local_dev_auth_persists_credentials_in_database(tmp_path: Path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    eng = create_engine(f"sqlite:///{tmp_path / 'auth.db'}")
    session_factory = sessionmaker(bind=eng, autoflush=False, autocommit=False)
    dev_settings = Settings(
        environment="development",
        local_dev_auth=True,
        supabase_jwt_secret="local-dev-secret-at-least-32-chars-long",
    )
    missing_file = tmp_path / "ephemeral_removed.json"

    with session_factory() as db1:
        auth1 = LocalDevAuthClient(settings=dev_settings, store_path=missing_file, db=db1)
        reg = auth1.sign_up(
            email="persist@render.dev", password="Password123!", full_name="Persistent User"
        )
        assert reg.user is not None

    assert not missing_file.exists()

    with session_factory() as db2:
        auth2 = LocalDevAuthClient(settings=dev_settings, store_path=missing_file, db=db2)
        logged = auth2.sign_in_with_password(email="persist@render.dev", password="Password123!")
        assert logged.session is not None and "access_token" in logged.session

    eng.dispose()
