"""Persistent object storage abstraction supporting Supabase Storage and local dev disks."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, NotFoundError

logger = logging.getLogger("finpilot.storage")


class ObjectStorageClient(Protocol):
    """Protocol for persistent document and site-photo storage."""

    def put_bytes(self, *, object_path: str, content: bytes, content_type: str) -> str: ...
    def get_bytes(self, *, object_path: str) -> bytes: ...
    def delete_object(self, *, object_path: str) -> None: ...
    def check_health(self) -> tuple[bool, str]: ...


def sanitize_object_key(path: str) -> str:
    """Prevent directory traversal and strip dangerous path characters."""
    normalized = path.replace("\\", "/").lstrip("/")
    segments = [re.sub(r"[^A-Za-z0-9._-]+", "_", seg).strip(".") for seg in normalized.split("/")]
    clean_segments = [seg for seg in segments if seg and seg != ".."]
    if not clean_segments:
        raise AppError("Invalid storage object path.", code="INVALID_STORAGE_PATH", status_code=400)
    return "/".join(clean_segments)


class LocalDiskStorageClient:
    """Local disk storage strictly restricted to development/test or explicit VPS mounts."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir).resolve()

    def _resolve(self, object_path: str) -> Path:
        key = sanitize_object_key(object_path)
        target = (self.root / key).resolve()
        if not str(target).startswith(str(self.root)):
            raise AppError(
                "Storage path escapes root directory.", code="INVALID_PATH", status_code=400
            )
        return target

    def put_bytes(self, *, object_path: str, content: bytes, content_type: str) -> str:
        _ = content_type
        key = sanitize_object_key(object_path)
        target = self._resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return key

    def get_bytes(self, *, object_path: str) -> bytes:
        target = self._resolve(object_path)
        if not target.exists():
            raise NotFoundError("Stored document file not found.")
        return target.read_bytes()

    def delete_object(self, *, object_path: str) -> None:
        target = self._resolve(object_path)
        target.unlink(missing_ok=True)

    def check_health(self) -> tuple[bool, str]:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            return True, "local_disk"
        except Exception as exc:
            return False, f"local_error:{exc}"


class SupabaseStorageClient:
    """Private-bucket object storage backed by Supabase Storage REST API."""

    def __init__(
        self,
        *,
        supabase_url: str,
        service_role_key: str,
        bucket: str,
        timeout_seconds: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not supabase_url or not service_role_key or not bucket:
            raise AppError(
                "Supabase Storage requires SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, and bucket.",
                code="STORAGE_MISCONFIGURED",
                status_code=500,
            )
        self.base_url = supabase_url.rstrip("/")
        self.service_role_key = service_role_key
        self.bucket = bucket
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    def _headers(self, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.service_role_key}",
            "apikey": self.service_role_key,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def put_bytes(self, *, object_path: str, content: bytes, content_type: str) -> str:
        key = sanitize_object_key(object_path)
        encoded = "/".join(quote(part, safe="") for part in key.split("/"))
        url = f"{self.base_url}/storage/v1/object/{self.bucket}/{encoded}"
        headers = {**self._headers(content_type or "application/octet-stream"), "x-upsert": "true"}
        try:
            with httpx.Client(timeout=self.timeout_seconds, transport=self.transport) as client:
                resp = client.post(url, headers=headers, content=content)
        except httpx.HTTPError as exc:
            logger.error("Supabase storage upload error", extra={"extra_fields": {"err": str(exc)}})
            raise AppError(
                "Failed to upload file to persistent storage.",
                code="STORAGE_UPLOAD_ERROR",
                status_code=502,
            ) from exc

        if resp.status_code not in (200, 201):
            raise AppError(
                f"Persistent storage rejected upload ({resp.status_code}).",
                code="STORAGE_UPLOAD_FAILED",
                status_code=502,
            )
        return key

    def get_bytes(self, *, object_path: str) -> bytes:
        key = sanitize_object_key(object_path)
        encoded = "/".join(quote(part, safe="") for part in key.split("/"))
        url = f"{self.base_url}/storage/v1/object/authenticated/{self.bucket}/{encoded}"
        try:
            with httpx.Client(timeout=self.timeout_seconds, transport=self.transport) as client:
                resp = client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            raise AppError(
                "Failed to read file from persistent storage.",
                code="STORAGE_READ_ERROR",
                status_code=502,
            ) from exc

        if resp.status_code == 404:
            raise NotFoundError("Stored document file not found.")
        if resp.status_code != 200:
            raise AppError(
                f"Persistent storage failed to retrieve object ({resp.status_code}).",
                code="STORAGE_READ_FAILED",
                status_code=502,
            )
        return resp.content

    def delete_object(self, *, object_path: str) -> None:
        key = sanitize_object_key(object_path)
        encoded = "/".join(quote(part, safe="") for part in key.split("/"))
        url = f"{self.base_url}/storage/v1/object/{self.bucket}/{encoded}"
        try:
            with httpx.Client(timeout=self.timeout_seconds, transport=self.transport) as client:
                resp = client.delete(url, headers=self._headers())
        except httpx.HTTPError as exc:
            logger.warning(
                "Supabase storage delete error", extra={"extra_fields": {"err": str(exc)}}
            )
            return

        if resp.status_code not in (200, 204, 404):
            logger.warning(
                "Supabase storage delete returned unexpected status",
                extra={"extra_fields": {"status": resp.status_code, "key": key}},
            )

    def check_health(self) -> tuple[bool, str]:
        url = f"{self.base_url}/storage/v1/bucket/{self.bucket}"
        timeout = min(self.timeout_seconds, 5.0)
        try:
            with httpx.Client(timeout=timeout, transport=self.transport) as client:
                resp = client.get(url, headers=self._headers())
            if resp.status_code == 200:
                return True, f"supabase_bucket:{self.bucket}"
            return False, f"supabase_bucket_status:{resp.status_code}"
        except httpx.HTTPError as exc:
            return False, f"supabase_unreachable:{exc.__class__.__name__}"


def get_storage_client(settings: Settings | None = None) -> ObjectStorageClient:
    """Resolve active persistent storage client based on runtime environment."""
    cfg = settings or get_settings()
    if cfg.resolved_storage_backend == "supabase":
        return SupabaseStorageClient(
            supabase_url=cfg.supabase_url,
            service_role_key=cfg.supabase_service_role_key,
            bucket=cfg.supabase_storage_bucket,
            timeout_seconds=cfg.storage_timeout_seconds,
        )
    if cfg.environment == "production" and not cfg.allow_local_storage_volume:
        raise AppError(
            "Local ephemeral disk storage is blocked in production.",
            code="EPHEMERAL_STORAGE_FORBIDDEN",
            status_code=500,
        )
    return LocalDiskStorageClient(cfg.document_storage_dir)
