"""Request canonical hashing and SQLite-backed idempotency guarantees."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from decimal import Decimal
from typing import Any
from uuid import uuid4


class IdempotencyConflictError(ValueError):
    """Raised when the same idempotency key is reused with a different request payload."""


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def compute_request_hash(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash from a canonical JSON payload."""
    canonical = json.dumps(
        payload,
        default=_json_default,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_or_store_replay(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    operation: str,
    idempotency_key: str,
    request_hash: str,
) -> tuple[int, dict[str, Any]] | None:
    """Return stored (status, response_body) on matching replay or raise on conflict."""
    row = conn.execute(
        """
        SELECT request_hash, response_status, response_body
        FROM idempotency_records
        WHERE user_id = ? AND operation = ? AND idempotency_key = ?
        """,
        (user_id, operation, idempotency_key),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise IdempotencyConflictError(
            "Idempotency-Key was already used with different request parameters."
        )
    return int(row["response_status"]), json.loads(row["response_body"])


def save_idempotency_record(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    operation: str,
    idempotency_key: str,
    request_hash: str,
    response_status: int,
    response_body: dict[str, Any],
    resource_id: str | None,
    created_at: str,
) -> str:
    """Persist an idempotency record inside the active transaction."""
    record_id = f"idem_{uuid4().hex}"
    conn.execute(
        """
        INSERT INTO idempotency_records (
            id, user_id, operation, idempotency_key, request_hash,
            response_status, response_body, resource_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record_id,
            user_id,
            operation,
            idempotency_key,
            request_hash,
            response_status,
            json.dumps(response_body, default=_json_default, ensure_ascii=False),
            resource_id,
            created_at,
        ),
    )
    return record_id
