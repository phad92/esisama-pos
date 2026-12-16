import contextvars
import json
import logging
import re
from typing import Any

from app.core.time import to_utc_iso, utc_now

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
tenant_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("tenant_id", default="-")
branch_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("branch_id", default="-")
terminal_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("terminal_id", default="-")

_SENSITIVE_KEY_RE = re.compile(
    r"(password|token|secret|pin|authorization|api_key|signature|verifier|salt)",
    re.IGNORECASE,
)


def sanitize_log_value(value: Any) -> Any:
    """Recursively redact sensitive keys from structured log payloads."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY_RE.search(str(key)):
                sanitized[str(key)] = "[REDACTED]"
            else:
                sanitized[str(key)] = sanitize_log_value(item)
        return sanitized
    if isinstance(value, list):
        return [sanitize_log_value(item) for item in value]
    return value


class JsonLogFormatter(logging.Formatter):
    """Structured JSON formatter injecting correlation, tenant, branch, and terminal context."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": to_utc_iso(utc_now()),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_ctx.get(),
            "tenant_id": tenant_id_ctx.get(),
            "branch_id": branch_id_ctx.get(),
            "terminal_id": terminal_id_ctx.get(),
        }
        extra_data = getattr(record, "extra_data", None)
        if isinstance(extra_data, dict):
            payload["context"] = sanitize_log_value(extra_data)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"), default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root and uvicorn loggers to emit structured JSON."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level.upper())

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.addHandler(handler)
        logger.propagate = False


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
