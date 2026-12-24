"""HTTP request middleware for correlation IDs and structured access logging."""

import logging
import time
import uuid

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.logging import organization_id_ctx, request_id_ctx, user_id_ctx

logger = logging.getLogger("finpilot.http")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attaches a unique X-Request-ID and emits structured request completion logs."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        req_token = request_id_ctx.set(request_id)
        org_token = organization_id_ctx.set(request.headers.get("X-Organization-ID"))
        user_token = user_id_ctx.set(None)
        started = time.perf_counter()

        try:
            response = await call_next(request)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "HTTP request processed",
                extra={
                    "extra_fields": {
                        "method": request.method,
                        "path": request.url.path,
                        "duration_ms": duration_ms,
                    }
                },
            )
            request_id_ctx.reset(req_token)
            organization_id_ctx.reset(org_token)
            user_id_ctx.reset(user_token)

        response.headers["X-Request-ID"] = request_id
        return response
