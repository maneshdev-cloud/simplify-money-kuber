"""FastAPI Stage 2 routes: SIP creation, pause/resume/cancel, due execution, and listing."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.errors import ApiError, require_idempotency_key
from app.domain.gold import calculate_gold_quantity
from app.domain.money import format_grams, format_inr, paise_to_inr
from app.domain.services import (
    execute_sip_create_operation,
    execute_sip_transition_operation,
    format_sip_row,
    parse_iso_date,
    utc_now,
)
from app.domain.sips import advance_due_date
from app.infrastructure.db import transaction
from app.infrastructure.logging_config import get_trace_id, log_event
from app.infrastructure.price_provider import (
    GoldPriceProvider,
    PriceUnavailableError,
    persist_price_snapshot,
)

sip_router = APIRouter()


class CreateSipRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    amount_inr: Any
    frequency: str = Field(..., min_length=1, max_length=24)
    start_date: str = Field(..., min_length=10, max_length=10)
    day_of_month: int | None = None
    end_date: str | None = Field(default=None, min_length=10, max_length=10)
    instalment_count: int | None = None
    allow_duplicate: bool = False


class ResumeSipRequest(BaseModel):
    as_of_date: str | None = Field(default=None, min_length=10, max_length=10)


class ExecuteDueSipsRequest(BaseModel):
    as_of_date: str | None = Field(default=None, min_length=10, max_length=10)
    user_id: str | None = Field(default=None, max_length=64)
    sip_id: str | None = Field(default=None, max_length=64)


def _logger() -> logging.Logger:
    return logging.getLogger("kuber")


@sip_router.post("/sips")
def create_sip(
    payload: CreateSipRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    clean_key, _ = require_idempotency_key(
        idempotency_key, operation_label="SIP creation"
    )
    status_code, body = execute_sip_create_operation(
        conn=request.app.state.db_conn,
        db_lock=request.app.state.db_lock,
        settings=request.app.state.settings,
        user_id=payload.user_id,
        raw_amount=payload.amount_inr,
        frequency=payload.frequency,
        start_date=payload.start_date,
        day_of_month=payload.day_of_month,
        end_date=payload.end_date,
        instalment_count=payload.instalment_count,
        allow_duplicate=payload.allow_duplicate,
        idempotency_key=clean_key,
        trace_id=get_trace_id(),
    )
    return JSONResponse(status_code=status_code, content=body)


@sip_router.post("/sips/execute-due")
def execute_due_sips(
    request: Request,
    payload: ExecuteDueSipsRequest | None = Body(default=None),
) -> JSONResponse:
    settings = request.app.state.settings
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    price_provider: GoldPriceProvider = request.app.state.price_provider
    trace_id = get_trace_id()
    logger = _logger()

    req = payload or ExecuteDueSipsRequest()
    as_of = (
        parse_iso_date(req.as_of_date, field_name="as_of_date")
        if req.as_of_date is not None
        else utc_now().date()
    )
    as_of_iso = as_of.isoformat()

    filters: list[str] = []
    params: list[Any] = []
    if req.user_id is not None:
        filters.append("user_id = ?")
        params.append(req.user_id.strip())
    if req.sip_id is not None:
        filters.append("id = ?")
        params.append(req.sip_id.strip())
    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""

    with db_lock:
        sip_rows = conn.execute(
            f"SELECT * FROM sips {where_clause} ORDER BY created_at ASC, id ASC",
            params,
        ).fetchall()

    executed_instalments: list[dict[str, Any]] = []
    skipped_sips: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    for sip in sip_rows:
        sip_id = sip["id"]
        user_id = sip["user_id"]
        due_date = date.fromisoformat(sip["next_due_date"])
        sip_status = sip["status"]

        if sip_status in ("paused", "cancelled"):
            if due_date <= as_of:
                skipped_sips.append(
                    {
                        "sip_id": sip_id,
                        "user_id": user_id,
                        "status": sip_status,
                        "scheduled_date": due_date.isoformat(),
                        "reason": f"sip_{sip_status}",
                    }
                )
                log_event(
                    logger,
                    "sip_instalment_skipped",
                    user_id=user_id,
                    sip_id=sip_id,
                    scheduled_date=due_date.isoformat(),
                    reason=f"sip_{sip_status}",
                )
            continue

        if sip_status != "active" or due_date > as_of:
            continue

        run_count = 0
        cur_due = due_date
        max_instalments = sip["instalment_count"]
        end_date = date.fromisoformat(sip["end_date"]) if sip["end_date"] else None

        while cur_due <= as_of and run_count < settings.max_catchup_instalments_per_run:
            if end_date is not None and cur_due > end_date:
                with db_lock:
                    with transaction(conn, immediate=True):
                        conn.execute(
                            "UPDATE sips SET status = 'completed', updated_at = ? WHERE id = ?",
                            (utc_now().isoformat(), sip_id),
                        )
                break

            with db_lock:
                executed_so_far = conn.execute(
                    "SELECT COUNT(*) FROM sip_instalments WHERE sip_id = ? AND status = 'executed'",
                    (sip_id,),
                ).fetchone()[0]
                if max_instalments is not None and executed_so_far >= max_instalments:
                    with transaction(conn, immediate=True):
                        conn.execute(
                            "UPDATE sips SET status = 'completed', updated_at = ? WHERE id = ?",
                            (utc_now().isoformat(), sip_id),
                        )
                    break

                already_exists = conn.execute(
                    "SELECT 1 FROM sip_instalments WHERE sip_id = ? AND scheduled_date = ?",
                    (sip_id, cur_due.isoformat()),
                ).fetchone()
                if already_exists is not None:
                    cur_due = advance_due_date(
                        cur_due,
                        frequency=sip["frequency"],
                        anchor_day=sip["day_of_month"],
                    )
                    continue

            log_event(
                logger,
                "price_fetch_started",
                user_id=user_id,
                sip_id=sip_id,
                scheduled_date=cur_due.isoformat(),
                mode=settings.price_provider_mode,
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
                    sip_id=sip_id,
                    scheduled_date=cur_due.isoformat(),
                    reason=str(exc),
                )
                failures.append(
                    {
                        "sip_id": sip_id,
                        "user_id": user_id,
                        "scheduled_date": cur_due.isoformat(),
                        "code": "price_unavailable",
                        "detail": str(exc),
                        "trace_id": trace_id,
                    }
                )
                break

            log_event(
                logger,
                "price_fetch_succeeded",
                user_id=user_id,
                sip_id=sip_id,
                price_per_gram_inr=format_inr(quote.price_per_gram_inr),
                price_source=quote.source,
            )

            amount_paise = int(sip["amount_paise"])
            amount_inr = paise_to_inr(amount_paise)
            gold_calc = calculate_gold_quantity(amount_inr, quote.price_per_gram_inr)
            next_due = advance_due_date(
                cur_due,
                frequency=sip["frequency"],
                anchor_day=sip["day_of_month"],
            )
            now_iso = utc_now().isoformat()
            instalment_id = f"inst_{uuid4().hex[:16]}"
            ledger_id = f"led_{uuid4().hex[:16]}"
            inst_idem_key = f"sip:{sip_id}:{cur_due.isoformat()}"

            with db_lock:
                with transaction(conn, immediate=True):
                    fresh_sip = conn.execute(
                        "SELECT status FROM sips WHERE id = ?",
                        (sip_id,),
                    ).fetchone()
                    if fresh_sip is None or fresh_sip["status"] != "active":
                        break

                    persist_price_snapshot(conn, quote)
                    conn.execute(
                        """
                        INSERT INTO sip_instalments (
                            id, sip_id, user_id, scheduled_date, executed_at, amount_paise,
                            gold_quantity_grams, price_per_gram_inr, price_snapshot_id,
                            status, idempotency_key, trace_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'executed', ?, ?)
                        """,
                        (
                            instalment_id,
                            sip_id,
                            user_id,
                            cur_due.isoformat(),
                            now_iso,
                            amount_paise,
                            format_grams(gold_calc.gold_quantity_grams),
                            format_inr(gold_calc.price_per_gram_inr),
                            quote.snapshot_id,
                            inst_idem_key,
                            trace_id,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO ledger_entries (
                            id, user_id, entry_type, source_id, amount_paise,
                            gold_quantity_grams, price_per_gram_inr, status, trace_id, created_at
                        ) VALUES (?, ?, 'sip_instalment', ?, ?, ?, ?, 'executed', ?, ?)
                        """,
                        (
                            ledger_id,
                            user_id,
                            instalment_id,
                            amount_paise,
                            format_grams(gold_calc.gold_quantity_grams),
                            format_inr(gold_calc.price_per_gram_inr),
                            trace_id,
                            now_iso,
                        ),
                    )
                    new_total = executed_so_far + 1
                    reached_count = max_instalments is not None and new_total >= max_instalments
                    reached_end = end_date is not None and next_due > end_date
                    new_status = "completed" if (reached_count or reached_end) else "active"
                    conn.execute(
                        """
                        UPDATE sips
                        SET next_due_date = ?, status = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (next_due.isoformat(), new_status, now_iso, sip_id),
                    )

            executed_instalments.append(
                {
                    "instalment_id": instalment_id,
                    "sip_id": sip_id,
                    "user_id": user_id,
                    "scheduled_date": cur_due.isoformat(),
                    "amount_inr": format_inr(gold_calc.amount_inr),
                    "gold_price_per_gram_inr": format_inr(gold_calc.price_per_gram_inr),
                    "gold_quantity_grams": format_grams(gold_calc.gold_quantity_grams),
                    "next_due_date": next_due.isoformat(),
                    "sip_status": new_status,
                    "trace_id": trace_id,
                }
            )
            log_event(
                logger,
                "sip_instalment_executed",
                user_id=user_id,
                sip_id=sip_id,
                instalment_id=instalment_id,
                scheduled_date=cur_due.isoformat(),
                amount_inr=format_inr(gold_calc.amount_inr),
                gold_quantity_grams=format_grams(gold_calc.gold_quantity_grams),
            )
            log_event(
                logger,
                "ledger_entry_created",
                user_id=user_id,
                ledger_id=ledger_id,
                entry_type="sip_instalment",
                source_id=instalment_id,
            )

            run_count += 1
            cur_due = next_due
            if new_status != "active":
                break

    return JSONResponse(
        status_code=200,
        content={
            "as_of_date": as_of_iso,
            "executed_count": len(executed_instalments),
            "executed_instalments": executed_instalments,
            "skipped_sips": skipped_sips,
            "failures": failures,
            "trace_id": trace_id,
        },
    )


@sip_router.post("/sips/{sip_id}/pause")
def pause_sip(
    sip_id: str,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    clean_key, _ = require_idempotency_key(idempotency_key, operation_label="sip_pause")
    status_code, body = execute_sip_transition_operation(
        conn=request.app.state.db_conn,
        db_lock=request.app.state.db_lock,
        sip_id=sip_id,
        operation="sip_pause",
        target_status="paused",
        idempotency_key=clean_key,
        trace_id=get_trace_id(),
    )
    return JSONResponse(status_code=status_code, content=body)


@sip_router.post("/sips/{sip_id}/resume")
def resume_sip(
    sip_id: str,
    request: Request,
    payload: ResumeSipRequest | None = Body(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    clean_key, _ = require_idempotency_key(idempotency_key, operation_label="sip_resume")
    status_code, body = execute_sip_transition_operation(
        conn=request.app.state.db_conn,
        db_lock=request.app.state.db_lock,
        sip_id=sip_id,
        operation="sip_resume",
        target_status="active",
        idempotency_key=clean_key,
        trace_id=get_trace_id(),
        resume_as_of=payload.as_of_date if payload else None,
    )
    return JSONResponse(status_code=status_code, content=body)


@sip_router.post("/sips/{sip_id}/cancel")
def cancel_sip(
    sip_id: str,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    clean_key, _ = require_idempotency_key(idempotency_key, operation_label="sip_cancel")
    status_code, body = execute_sip_transition_operation(
        conn=request.app.state.db_conn,
        db_lock=request.app.state.db_lock,
        sip_id=sip_id,
        operation="sip_cancel",
        target_status="cancelled",
        idempotency_key=clean_key,
        trace_id=get_trace_id(),
    )
    return JSONResponse(status_code=status_code, content=body)


@sip_router.get("/users/{user_id}/sips")
def list_user_sips(user_id: str, request: Request) -> JSONResponse:
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    trace_id = get_trace_id()
    clean_user_id = user_id.strip()

    with db_lock:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (clean_user_id,)).fetchone() is None:
            raise ApiError(
                status_code=404,
                code="user_not_found",
                detail=f"User '{clean_user_id}' does not exist.",
            )

        rows = conn.execute(
            """
            SELECT s.*, COALESCE(cnt.executed_count, 0) AS executed_count
            FROM sips s
            LEFT JOIN (
                SELECT sip_id, COUNT(*) AS executed_count
                FROM sip_instalments
                WHERE status = 'executed'
                GROUP BY sip_id
            ) cnt ON s.id = cnt.sip_id
            WHERE s.user_id = ?
            ORDER BY s.created_at ASC, s.id ASC
            """,
            (clean_user_id,),
        ).fetchall()

    sips = [
        format_sip_row(row, executed_count=int(row["executed_count"]))
        for row in rows
    ]
    return JSONResponse(
        status_code=200,
        content={
            "user_id": clean_user_id,
            "sips": sips,
            "count": len(sips),
            "trace_id": trace_id,
        },
    )
