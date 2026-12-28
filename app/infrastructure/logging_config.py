"""Structured JSON logging and per-request trace_id correlation."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

_trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="")

_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "password",
        "secret",
        "token",
        "idempotency_key",
        "raw_key",
    }
)


def new_trace_id() -> str:
    """Generate a URL-safe correlation trace ID."""
    return f"trc_{uuid.uuid4().hex[:16]}"


def set_trace_id(trace_id: str) -> contextvars.Token[str]:
    """Bind a trace_id for the current execution context."""
    return _trace_id_var.set(trace_id)


def reset_trace_id(token: contextvars.Token[str]) -> None:
    """Restore previous contextvar trace_id state."""
    _trace_id_var.reset(token)


def get_trace_id() -> str:
    """Read current trace_id or empty string if unbound."""
    return _trace_id_var.get()


def mask_idempotency_key(key: str | None) -> str | None:
    """Mask an Idempotency-Key for safe audit logging without exposing raw values."""
    if not key:
        return None
    stripped = key.strip()
    if len(stripped) <= 6:
        return f"***{stripped[-2:]}" if len(stripped) >= 2 else "***"
    return f"{stripped[:4]}...{stripped[-4:]}"


def _sanitize_fields(fields: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k, v in fields.items():
        if k.lower() in _SENSITIVE_KEYS:
            clean[k] = "[REDACTED]"
        elif v is not None:
            clean[k] = v
    return clean


class JsonLogFormatter(logging.Formatter):
    """Formats Python LogRecords into single-line JSON entries."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "event": getattr(record, "event", record.getMessage()),
            "trace_id": getattr(record, "trace_id", None) or get_trace_id() or None,
        }
        extra_fields = getattr(record, "fields", None)
        if isinstance(extra_fields, dict):
            payload.update(_sanitize_fields(extra_fields))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps({k: v for k, v in payload.items() if v is not None}, default=str)


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure root app logger cleanly once for structured JSON stdout logs."""
    logger = logging.getLogger("kuber")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
    logger.propagate = False
    return logger


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    trace_id: str | None = None,
    **fields: Any,
) -> None:
    """Emit a single structured JSON log event with automatic trace_id correlation."""
    logger.log(
        level,
        event,
        extra={
            "event": event,
            "trace_id": trace_id or get_trace_id(),
            "fields": fields,
        },
    )
