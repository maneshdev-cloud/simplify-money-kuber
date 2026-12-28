"""FastAPI Stage 1 routes: health, users, idempotent purchases, and append-only ledger."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.domain.gold import calculate_gold_quantity
from app.domain.idempotency import (
    IdempotencyConflictError,
    check_or_store_replay,
    compute_request_hash,
    save_idempotency_record,
)
from app.domain.money import (
    GRAM_QUANT,
    InvalidAmountError,
    format_grams,
    format_inr,
    paise_to_inr,
    parse_inr_amount,
)
from app.infrastructure.db import transaction
from app.infrastructure.logging_config import get_trace_id, log_event, mask_idempotency_key
from app.infrastructure.models import EXPECTED_TABLES
from app.infrastructure.price_provider import (
    GoldPriceProvider,
    PriceUnavailableError,
    persist_price_snapshot,
)

USER_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

router = APIRouter()


class ApiError(Exception):
    """Structured domain or request error rendered as clean JSON with trace_id."""

    def __init__(self, *, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


class CreateUserRequest(BaseModel):
    user_id: str | None = Field(default=None, max_length=64)
    display_name: str = Field(..., min_length=1, max_length=120)


class CreatePurchaseRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    amount_inr: Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _logger() -> logging.Logger:
    return logging.getLogger("kuber")


@router.get("/health")
def health_check(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    trace_id = get_trace_id()

    with db_lock:
        try:
            conn.execute("SELECT 1;").fetchone()
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
            table_names = {r[0] for r in rows}
            db_ok = EXPECTED_TABLES.issubset(table_names)
        except Exception:
            db_ok = False

    status_code = 200 if db_ok else 503
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ok" if db_ok else "degraded",
            "service": "simplify-money-kuber",
            "version": settings.app_version,
            "db": "ok" if db_ok else "error",
            "price_provider_mode": settings.price_provider_mode,
            "trace_id": trace_id,
        },
    )


@router.post("/users")
def create_or_fetch_user(payload: CreateUserRequest, request: Request) -> JSONResponse:
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    trace_id = get_trace_id()

    display_name = payload.display_name.strip()
    if not display_name:
        raise ApiError(
            status_code=422,
            code="invalid_display_name",
            detail="display_name must not be blank.",
        )

    if payload.user_id is None:
        user_id = f"usr_{uuid4().hex[:12]}"
    else:
        user_id = payload.user_id.strip()
        if not USER_ID_PATTERN.match(user_id):
            raise ApiError(
                status_code=422,
                code="invalid_user_id",
                detail="user_id must be 1-64 characters of letters, digits, '.', '_', or '-'.",
            )

    now_iso = _utc_now_iso()
    with db_lock:
        with transaction(conn, immediate=True):
            existing = conn.execute(
                "SELECT id, display_name, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if existing is not None:
                return JSONResponse(
                    status_code=200,
                    content={
                        "user_id": existing["id"],
                        "display_name": existing["display_name"],
                        "created_at": existing["created_at"],
                        "trace_id": trace_id,
                    },
                )

            conn.execute(
                "INSERT INTO users (id, display_name, created_at) VALUES (?, ?, ?)",
                (user_id, display_name, now_iso),
            )
            log_event(_logger(), "user_created", user_id=user_id)
            return JSONResponse(
                status_code=201,
                content={
                    "user_id": user_id,
                    "display_name": display_name,
                    "created_at": now_iso,
                    "trace_id": trace_id,
                },
            )


@router.post("/purchases")
def create_purchase(
    payload: CreatePurchaseRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    settings = request.app.state.settings
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    price_provider: GoldPriceProvider = request.app.state.price_provider
    trace_id = get_trace_id()
    logger = _logger()

    if idempotency_key is None or not idempotency_key.strip():
        raise ApiError(
            status_code=400,
            code="missing_idempotency_key",
            detail="Idempotency-Key header is required for purchase execution.",
        )
    clean_key = idempotency_key.strip()
    if len(clean_key) > 128:
        raise ApiError(
            status_code=400,
            code="invalid_idempotency_key",
            detail="Idempotency-Key must be at most 128 characters.",
        )
    masked_key = mask_idempotency_key(clean_key)

    user_id = payload.user_id.strip()
    if not USER_ID_PATTERN.match(user_id):
        raise ApiError(
            status_code=422,
            code="invalid_user_id",
            detail="Invalid user_id format.",
        )

    try:
        amount_inr, amount_paise = parse_inr_amount(
            payload.amount_inr,
            min_amount=settings.min_purchase_inr,
            max_amount=settings.max_txn_inr,
        )
    except InvalidAmountError as exc:
        raise ApiError(status_code=422, code="invalid_amount", detail=str(exc)) from exc

    request_hash = compute_request_hash(
        {
            "operation": "purchase",
            "user_id": user_id,
            "amount_inr": format_inr(amount_inr),
        }
    )

    with db_lock:
        user_row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if user_row is None:
            raise ApiError(
                status_code=404,
                code="user_not_found",
                detail=f"User '{user_id}' does not exist.",
            )

        try:
            cached = check_or_store_replay(
                conn,
                user_id=user_id,
                operation="purchase",
                idempotency_key=clean_key,
                request_hash=request_hash,
            )
        except IdempotencyConflictError as exc:
            log_event(
                logger,
                "idempotency_conflict",
                level=logging.WARNING,
                user_id=user_id,
                operation="purchase",
                masked_idempotency_key=masked_key,
            )
            raise ApiError(
                status_code=409,
                code="idempotency_conflict",
                detail=str(exc),
            ) from exc

        if cached is not None:
            cached_status, cached_body = cached
            log_event(
                logger,
                "purchase_duplicate_replayed",
                user_id=user_id,
                purchase_id=cached_body.get("purchase_id"),
                masked_idempotency_key=masked_key,
            )
            replayed_body = dict(cached_body)
            replayed_body["replayed"] = True
            return JSONResponse(status_code=cached_status, content=replayed_body)

    log_event(
        logger,
        "price_fetch_started",
        user_id=user_id,
        mode=settings.price_provider_mode,
        masked_idempotency_key=masked_key,
    )
    try:
        with db_lock:
            quote = price_provider.get_quote(conn)
    except PriceUnavailableError as exc:
        log_event(
            logger,
            "price_fetch_failed",
            level=logging.ERROR,
            user_id=user_id,
            mode=settings.price_provider_mode,
            masked_idempotency_key=masked_key,
            reason=str(exc),
        )
        raise ApiError(
            status_code=503,
            code="price_unavailable",
            detail=f"Gold price unavailable: {exc}",
        ) from exc

    log_event(
        logger,
        "price_fetch_succeeded",
        user_id=user_id,
        price_per_gram_inr=format_inr(quote.price_per_gram_inr),
        price_source=quote.source,
        is_fallback=quote.is_fallback,
    )

    gold_calc = calculate_gold_quantity(amount_inr, quote.price_per_gram_inr)
    now_iso = _utc_now_iso()
    purchase_id = f"pur_{uuid4().hex[:16]}"
    ledger_id = f"led_{uuid4().hex[:16]}"

    response_body: dict[str, Any] = {
        "purchase_id": purchase_id,
        "user_id": user_id,
        "amount_inr": format_inr(gold_calc.amount_inr),
        "gold_price_per_gram_inr": format_inr(gold_calc.price_per_gram_inr),
        "gold_quantity_grams": format_grams(gold_calc.gold_quantity_grams),
        "price_source": quote.source,
        "price_timestamp": quote.fetched_at,
        "status": "completed",
        "replayed": False,
        "trace_id": trace_id,
        "created_at": now_iso,
    }

    with db_lock:
        with transaction(conn, immediate=True):
            try:
                recheck = check_or_store_replay(
                    conn,
                    user_id=user_id,
                    operation="purchase",
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                )
            except IdempotencyConflictError as exc:
                raise ApiError(
                    status_code=409,
                    code="idempotency_conflict",
                    detail=str(exc),
                ) from exc

            if recheck is not None:
                cached_status, cached_body = recheck
                replayed_body = dict(cached_body)
                replayed_body["replayed"] = True
                return JSONResponse(status_code=cached_status, content=replayed_body)

            persist_price_snapshot(conn, quote)
            conn.execute(
                """
                INSERT INTO purchases (
                    id, user_id, amount_paise, amount_inr, gold_quantity_grams,
                    price_per_gram_inr, price_snapshot_id, price_source, price_timestamp,
                    status, idempotency_key, request_hash, trace_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?)
                """,
                (
                    purchase_id,
                    user_id,
                    amount_paise,
                    response_body["amount_inr"],
                    response_body["gold_quantity_grams"],
                    response_body["gold_price_per_gram_inr"],
                    quote.snapshot_id,
                    quote.source,
                    quote.fetched_at,
                    clean_key,
                    request_hash,
                    trace_id,
                    now_iso,
                ),
            )
            conn.execute(
                """
                INSERT INTO ledger_entries (
                    id, user_id, entry_type, source_id, amount_paise,
                    gold_quantity_grams, price_per_gram_inr, status, trace_id, created_at
                ) VALUES (?, ?, 'purchase', ?, ?, ?, ?, 'completed', ?, ?)
                """,
                (
                    ledger_id,
                    user_id,
                    purchase_id,
                    amount_paise,
                    response_body["gold_quantity_grams"],
                    response_body["gold_price_per_gram_inr"],
                    trace_id,
                    now_iso,
                ),
            )
            save_idempotency_record(
                conn,
                user_id=user_id,
                operation="purchase",
                idempotency_key=clean_key,
                request_hash=request_hash,
                response_status=201,
                response_body=response_body,
                resource_id=purchase_id,
                created_at=now_iso,
            )

    log_event(
        logger,
        "purchase_created",
        user_id=user_id,
        purchase_id=purchase_id,
        amount_inr=response_body["amount_inr"],
        gold_quantity_grams=response_body["gold_quantity_grams"],
        masked_idempotency_key=masked_key,
    )
    log_event(
        logger,
        "ledger_entry_created",
        user_id=user_id,
        ledger_id=ledger_id,
        entry_type="purchase",
        source_id=purchase_id,
    )
    return JSONResponse(status_code=201, content=response_body)


@router.get("/users/{user_id}/ledger")
def get_user_ledger(user_id: str, request: Request) -> JSONResponse:
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    trace_id = get_trace_id()
    clean_user_id = user_id.strip()

    with db_lock:
        user_row = conn.execute(
            "SELECT id, display_name FROM users WHERE id = ?",
            (clean_user_id,),
        ).fetchone()
        if user_row is None:
            raise ApiError(
                status_code=404,
                code="user_not_found",
                detail=f"User '{clean_user_id}' does not exist.",
            )

        rows = conn.execute(
            """
            SELECT
                l.id AS ledger_id,
                l.entry_type,
                l.source_id,
                l.amount_paise,
                l.gold_quantity_grams,
                l.price_per_gram_inr,
                l.status,
                l.trace_id,
                l.created_at,
                COALESCE(p.idempotency_key, si.idempotency_key) AS raw_idempotency_key
            FROM ledger_entries l
            LEFT JOIN purchases p
                ON l.entry_type = 'purchase' AND l.source_id = p.id
            LEFT JOIN sip_instalments si
                ON l.entry_type = 'sip_instalment' AND l.source_id = si.id
            WHERE l.user_id = ?
            ORDER BY l.created_at ASC, l.rowid ASC
            """,
            (clean_user_id,),
        ).fetchall()

    entries: list[dict[str, Any]] = []
    total_paise = 0
    total_grams = Decimal("0.0000")

    for row in rows:
        amount_inr = paise_to_inr(int(row["amount_paise"]))
        grams = Decimal(row["gold_quantity_grams"]).quantize(GRAM_QUANT)
        if row["status"] in ("completed", "executed"):
            total_paise += int(row["amount_paise"])
            total_grams = (total_grams + grams).quantize(GRAM_QUANT)

        entries.append(
            {
                "ledger_id": row["ledger_id"],
                "entry_type": row["entry_type"],
                "source_id": row["source_id"],
                "amount_inr": format_inr(amount_inr),
                "gold_quantity_grams": format_grams(grams),
                "price_per_gram_inr": row["price_per_gram_inr"],
                "status": row["status"],
                "idempotency_key_masked": mask_idempotency_key(row["raw_idempotency_key"]),
                "trace_id": row["trace_id"],
                "created_at": row["created_at"],
            }
        )

    return JSONResponse(
        status_code=200,
        content={
            "user_id": user_row["id"],
            "display_name": user_row["display_name"],
            "entries": entries,
            "summary": {
                "entry_count": len(entries),
                "total_invested_inr": format_inr(paise_to_inr(total_paise)),
                "total_gold_grams": format_grams(total_grams),
            },
            "trace_id": trace_id,
        },
    )
