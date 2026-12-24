"""HTTP request middleware for correlation IDs and structured access logging."""

import logging
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import organization_id_ctx, request_id_ctx, user_id_ctx

logger = logging.getLogger("finpilot.http")


class RequestContextMiddleware:
    """Pure ASGI middleware attaching X-Request-ID while preserving outer CORS on errors."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_headers = dict(scope.get("headers") or [])
        request_id = raw_headers.get(b"x-request-id", b"").decode("latin-1").strip() or str(
            uuid.uuid4()
        )
        org_header = raw_headers.get(b"x-organization-id", b"").decode("latin-1").strip() or None

        req_token = request_id_ctx.set(request_id)
        org_token = organization_id_ctx.set(org_header)
        user_token = user_id_ctx.set(None)
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "HTTP request processed",
                extra={
                    "extra_fields": {
                        "method": scope.get("method"),
                        "path": scope.get("path"),
                        "duration_ms": duration_ms,
                    }
                },
            )
            request_id_ctx.reset(req_token)
            organization_id_ctx.reset(org_token)
            user_id_ctx.reset(user_token)
