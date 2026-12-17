"""Structured request logging + optional Sentry, kept dependency-light."""

from __future__ import annotations

import json
import logging
import time
import uuid
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware

from .config import Settings

log = logging.getLogger("trustmcp.access")
request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = request_id.get()
        if rid is not None:
            entry["rid"] = rid
        if record.exc_info:
            entry["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def configure_logging(settings: Settings) -> None:
    level = logging.DEBUG if settings.environment == "development" else logging.INFO
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler])


def init_sentry(settings: Settings) -> None:
    if not settings.sentry_dsn:
        return
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=settings.sentry_dsn, environment=settings.environment, traces_sample_rate=0.1
        )
        log.info("sentry initialized")
    except Exception as e:  # pragma: no cover
        log.warning("sentry init failed: %s", e)


class AccessLogMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        token = request_id.set(rid)
        try:
            start = time.perf_counter()
            response = await call_next(request)
            dur_ms = round((time.perf_counter() - start) * 1000, 1)
            response.headers["X-Request-Id"] = rid
            log.info(
                "rid=%s %s %s -> %s %sms",
                rid,
                request.method,
                request.url.path,
                response.status_code,
                dur_ms,
            )
            return response
        finally:
            request_id.reset(token)
