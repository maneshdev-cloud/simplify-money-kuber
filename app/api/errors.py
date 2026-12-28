"""Shared FastAPI error types and Idempotency-Key header validation."""

from __future__ import annotations

from typing import Any

from app.infrastructure.logging_config import mask_idempotency_key


class ApiError(Exception):
    """Structured domain or request error rendered as clean JSON with trace_id."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        detail: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.extra = extra or {}


def require_idempotency_key(
    idempotency_key: str | None,
    *,
    operation_label: str = "this operation",
) -> tuple[str, str | None]:
    """Validate required Idempotency-Key header and return (clean_key, masked_key)."""
    if idempotency_key is None or not idempotency_key.strip():
        raise ApiError(
            status_code=400,
            code="missing_idempotency_key",
            detail=f"Idempotency-Key header is required for {operation_label}.",
        )
    clean_key = idempotency_key.strip()
    if len(clean_key) > 128:
        raise ApiError(
            status_code=400,
            code="invalid_idempotency_key",
            detail="Idempotency-Key must be at most 128 characters.",
        )
    return clean_key, mask_idempotency_key(clean_key)
