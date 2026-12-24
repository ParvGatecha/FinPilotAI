"""Application configuration loaded exclusively from environment variables."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_SAMPLE_SECRET_MARKERS = (
    "change-me",
    "your-supabase",
    "dev-only",
    "example",
    "placeholder",
    "finpilot_dev_password",
)


class Settings(BaseSettings):
    """Typed runtime settings separating development, staging, test, and production modes."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "FinPilot AI API"
    app_version: str = "0.1.0"
    environment: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    api_v1_prefix: str = "/api/v1"

    # Database & Connection Pooling (tuned for Supabase PgBouncer & free-tier limits)
    database_url: str = Field(
        default="sqlite:///./finpilot_dev.db",
        description="SQLAlchemy database connection URI provided via DATABASE_URL.",
    )
    db_echo: bool = False
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_timeout: int = Field(default=30, ge=5, le=120)
    db_pool_recycle: int = Field(default=300, ge=30, le=3600)
    db_use_null_pool: bool = Field(
        default=False,
        description="Enable NullPool when connecting via Supabase Transaction Pooler (port 6543).",
    )
    db_statement_timeout_ms: int = Field(default=15000, ge=1000, le=120000)

    # Strict CORS & Edge Security
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    cors_allow_methods: list[str] = Field(
        default_factory=lambda: ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    )
    cors_allow_headers: list[str] = Field(
        default_factory=lambda: [
            "Authorization",
            "Content-Type",
            "X-Organization-ID",
            "Idempotency-Key",
            "X-Ingestion-Secret",
            "X-Request-ID",
        ]
    )

    # Supabase Auth & Persistent Object Storage
    local_dev_auth: bool = Field(
        default=False,
        description="Enable offline HS256 dev auth strictly in development/test.",
    )
    allow_dev_self_approval: bool = Field(
        default=False,
        description="Permit single-user Reviewer/Checker self-approval strictly in development.",
    )
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""
    supabase_jwt_secret: str = ""
    supabase_storage_bucket: str = "finpilot-documents"

    storage_backend: Literal["auto", "local", "supabase"] = "auto"
    allow_local_storage_volume: bool = False
    document_storage_dir: str = "./storage/documents"
    storage_timeout_seconds: float = 20.0

    # Document Intelligence & Configurable LLM Provider
    llm_provider: Literal["deterministic", "openai", "gemini", "anthropic", "openai_compatible"] = (
        "deterministic"
    )
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str = ""
    llm_timeout_seconds: float = 30.0

    # Automated Email / Gmail IMAP Ingestion
    email_imap_polling_enabled: bool = True
    email_poll_interval_seconds: int = Field(default=30, ge=5, le=3600)
    email_imap_default_host: str = "imap.gmail.com"
    email_imap_default_port: int = Field(default=993, ge=1, le=65535)

    # Error Monitoring (Sentry DSN & Optional Webhook Alerting)
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = Field(default=0.1, ge=0.0, le=1.0)
    error_webhook_url: str = ""

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        url = str(value).strip()
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url.removeprefix("postgres://")
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url.removeprefix("postgresql://")
        return url

    @field_validator("cors_origins", "cors_allow_methods", "cors_allow_headers", mode="before")
    @classmethod
    def parse_string_list(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                return [
                    str(item).strip().rstrip("/")
                    for item in json.loads(stripped)
                    if str(item).strip()
                ]
            return [origin.strip().rstrip("/") for origin in stripped.split(",") if origin.strip()]
        return [str(origin).strip().rstrip("/") for origin in value if str(origin).strip()]

    @property
    def is_production_like(self) -> bool:
        return self.environment in ("production", "staging")

    @property
    def resolved_storage_backend(self) -> Literal["local", "supabase"]:
        if self.storage_backend in ("local", "supabase"):
            return self.storage_backend
        if self.is_production_like and self.supabase_url and self.supabase_service_role_key:
            return "supabase"
        return "local"

    def audit_production_readiness(self) -> list[str]:
        """Return blocking production misconfiguration errors; empty list means deploy-safe."""
        issues: list[str] = []
        if self.environment != "production":
            return issues

        if self.local_dev_auth:
            issues.append("LOCAL_DEV_AUTH=true is forbidden outside development/test.")
        if self.allow_dev_self_approval:
            issues.append("ALLOW_DEV_SELF_APPROVAL=true is forbidden outside development.")
        if self.debug:
            issues.append("DEBUG must be false in production.")
        if self.database_url.startswith("sqlite"):
            issues.append(
                "SQLite DATABASE_URL is forbidden in production; use Supabase PostgreSQL."
            )
        if any(m in self.database_url.lower() for m in _SAMPLE_SECRET_MARKERS):
            issues.append("DATABASE_URL contains placeholder or sample credentials.")
        if not self.cors_origins or any(o == "*" for o in self.cors_origins):
            issues.append("CORS_ORIGINS must declare explicit HTTPS origins without '*'.")
        if not self.supabase_url.startswith("https://"):
            issues.append("SUPABASE_URL must be an HTTPS Supabase project URL in production.")
        if not self.supabase_jwt_secret or len(self.supabase_jwt_secret) < 16:
            issues.append("SUPABASE_JWT_SECRET must be configured in production.")
        for label, val in (
            ("SUPABASE_ANON_KEY", self.supabase_anon_key),
            ("SUPABASE_SERVICE_ROLE_KEY", self.supabase_service_role_key),
            ("SUPABASE_JWT_SECRET", self.supabase_jwt_secret),
        ):
            if not val or any(m in val.lower() for m in _SAMPLE_SECRET_MARKERS):
                issues.append(f"{label} is missing or uses sample placeholder text.")

        if self.resolved_storage_backend == "local" and not self.allow_local_storage_volume:
            issues.append(
                "Ephemeral local filesystem storage is disabled in production; configure "
                "SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY "
                "(or ALLOW_LOCAL_STORAGE_VOLUME=true for VPS)."
            )
        if not self.sentry_dsn and not self.error_webhook_url:
            issues.append(
                "Configure SENTRY_DSN or ERROR_WEBHOOK_URL for production error monitoring."
            )
        return issues


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
