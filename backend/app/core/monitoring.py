"""Lightweight error monitoring dispatcher supporting Sentry Envelope API and error webhooks."""

from __future__ import annotations

import json
import logging
import traceback
import uuid
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from app.core.config import Settings, get_settings
from app.core.logging import organization_id_ctx, request_id_ctx, user_id_ctx

logger = logging.getLogger("finpilot.monitoring")


def _parse_sentry_dsn(dsn: str) -> tuple[str, str] | None:
    if not dsn.strip():
        return None
    parsed = urlparse(dsn.strip())
    if not parsed.scheme or not parsed.hostname or not parsed.username:
        return None
    project_id = parsed.path.strip("/")
    if not project_id:
        return None
    port_part = f":{parsed.port}" if parsed.port else ""
    envelope_url = f"{parsed.scheme}://{parsed.hostname}{port_part}/api/{project_id}/envelope/"
    return envelope_url, parsed.username


def report_exception(
    exc: BaseException,
    *,
    path: str | None = None,
    method: str | None = None,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
) -> bool:
    """Emit structured error notification to Sentry DSN and/or webhook safely."""
    cfg = settings or get_settings()
    event_id = uuid.uuid4().hex
    context_tags = {
        "environment": cfg.environment,
        "release": cfg.app_version,
        "request_id": request_id_ctx.get() or "",
        "organization_id": organization_id_ctx.get() or "",
        "user_id": user_id_ctx.get() or "",
        "http_path": path or "",
        "http_method": method or "",
    }
    sent = False

    dsn_parts = _parse_sentry_dsn(cfg.sentry_dsn)
    if dsn_parts is not None:
        envelope_url, public_key = dsn_parts
        event_payload = {
            "event_id": event_id,
            "timestamp": datetime.now(UTC).isoformat(),
            "platform": "python",
            "level": "error",
            "environment": cfg.environment,
            "release": cfg.app_version,
            "tags": {k: v for k, v in context_tags.items() if v},
            "exception": {
                "values": [
                    {
                        "type": exc.__class__.__name__,
                        "value": str(exc)[:500],
                    }
                ]
            },
        }
        envelope_header = json.dumps(
            {"event_id": event_id, "sent_at": datetime.now(UTC).isoformat()}
        )
        item_header = json.dumps({"type": "event"})
        body = f"{envelope_header}\n{item_header}\n{json.dumps(event_payload)}\n".encode()
        try:
            with httpx.Client(timeout=2.0, transport=transport) as client:
                client.post(
                    envelope_url,
                    headers={
                        "Content-Type": "application/x-sentry-envelope",
                        "X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={public_key}",
                    },
                    content=body,
                )
            sent = True
        except Exception as send_err:
            logger.warning("Failed to dispatch Sentry error envelope: %s", send_err)

    if cfg.error_webhook_url:
        webhook_payload = {
            "service": cfg.app_name,
            "event_id": event_id,
            "error_type": exc.__class__.__name__,
            "error_message": str(exc)[:500],
            "context": context_tags,
            "traceback_tail": traceback.format_exc().splitlines()[-6:],
        }
        try:
            with httpx.Client(timeout=2.0, transport=transport) as client:
                client.post(cfg.error_webhook_url, json=webhook_payload)
            sent = True
        except Exception as hook_err:
            logger.warning("Failed to dispatch error webhook: %s", hook_err)

    return sent
