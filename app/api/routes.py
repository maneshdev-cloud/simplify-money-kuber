"""FastAPI core routes: health, users, idempotent purchases, and append-only ledger."""

from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.errors import ApiError, require_idempotency_key
from app.domain.money import GRAM_QUANT, INR_QUANT, format_grams, format_inr, paise_to_inr
from app.domain.services import (
    USER_ID_PATTERN,
    execute_purchase_operation,
    utc_now,
)
from app.infrastructure.db import transaction
from app.infrastructure.logging_config import get_trace_id, log_event, mask_idempotency_key
from app.infrastructure.models import EXPECTED_TABLES
from app.infrastructure.price_provider import GoldPriceProvider, PriceUnavailableError

router = APIRouter()


class CreateUserRequest(BaseModel):
    user_id: str | None = Field(default=None, max_length=64)
    display_name: str = Field(..., min_length=1, max_length=120)


class CreatePurchaseRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    amount_inr: Any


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

    now_iso = utc_now().isoformat()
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
    clean_key, _ = require_idempotency_key(
        idempotency_key, operation_label="purchase execution"
    )
    status_code, body = execute_purchase_operation(
        conn=request.app.state.db_conn,
        db_lock=request.app.state.db_lock,
        settings=request.app.state.settings,
        price_provider=request.app.state.price_provider,
        user_id=payload.user_id,
        raw_amount=payload.amount_inr,
        idempotency_key=clean_key,
        trace_id=get_trace_id(),
    )
    return JSONResponse(status_code=status_code, content=body)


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


@router.get("/users/{user_id}/portfolio")
def get_user_portfolio(user_id: str, request: Request) -> JSONResponse:
    """Return exact Decimal holdings, weighted average cost, and spread-aware sell estimate."""
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    price_provider: GoldPriceProvider = request.app.state.price_provider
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

        ledger_rows = conn.execute(
            """
            SELECT amount_paise, gold_quantity_grams, status
            FROM ledger_entries
            WHERE user_id = ? AND status IN ('completed', 'executed')
            """,
            (clean_user_id,),
        ).fetchall()

        sip_counts = conn.execute(
            """
            SELECT status, COUNT(*) AS cnt
            FROM sips
            WHERE user_id = ?
            GROUP BY status
            """,
            (clean_user_id,),
        ).fetchall()

        try:
            quote = price_provider.get_quote(conn)
        except PriceUnavailableError:
            quote = None

    total_paise = sum(int(r["amount_paise"]) for r in ledger_rows)
    total_invested = paise_to_inr(total_paise)
    total_grams = sum(
        (Decimal(r["gold_quantity_grams"]) for r in ledger_rows),
        Decimal("0.0000"),
    ).quantize(GRAM_QUANT, rounding=ROUND_HALF_UP)

    if total_grams > Decimal("0.0000"):
        weighted_avg = (total_invested / total_grams).quantize(INR_QUANT, rounding=ROUND_HALF_UP)
    else:
        weighted_avg = Decimal("0.00")

    sip_map = {row["status"]: int(row["cnt"]) for row in sip_counts}

    indicative_buy_rate: str | None = None
    indicative_sell_rate: str | None = None
    indicative_sell_value: str | None = None
    price_source: str | None = None

    if quote is not None:
        buy_rate = quote.price_per_gram_inr
        # Illustrative 3% buy-sell spread matching Indian bullion market spreads
        sell_rate = (buy_rate * Decimal("0.97")).quantize(INR_QUANT, rounding=ROUND_HALF_UP)
        sell_val = (total_grams * sell_rate).quantize(INR_QUANT, rounding=ROUND_HALF_UP)
        indicative_buy_rate = format_inr(buy_rate)
        indicative_sell_rate = format_inr(sell_rate)
        indicative_sell_value = format_inr(sell_val)
        price_source = quote.source

    return JSONResponse(
        status_code=200,
        content={
            "user_id": user_row["id"],
            "display_name": user_row["display_name"],
            "total_invested_inr": format_inr(total_invested),
            "total_gold_grams": format_grams(total_grams),
            "weighted_avg_buy_price_inr": format_inr(weighted_avg),
            "executed_entries_count": len(ledger_rows),
            "active_sips_count": sip_map.get("active", 0),
            "paused_sips_count": sip_map.get("paused", 0),
            "cancelled_sips_count": sip_map.get("cancelled", 0),
            "indicative_buy_rate_inr": indicative_buy_rate,
            "indicative_sell_rate_inr": indicative_sell_rate,
            "indicative_sell_value_inr": indicative_sell_value,
            "price_source": price_source,
            "cost_transparency_note": (
                "Digital gold purchases typically incur 3% GST plus an ~3% buy-sell spread. "
                "Indicative sell value assumes a 3% spread against the current gold rate."
            ),
            "trace_id": trace_id,
        },
    )
