"""FastAPI Stage 2 routes: SIP creation, pause/resume/cancel, due execution, and listing."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.errors import ApiError, require_idempotency_key
from app.domain.gold import calculate_gold_quantity
from app.domain.idempotency import (
    IdempotencyConflictError,
    check_or_store_replay,
    compute_request_hash,
    save_idempotency_record,
)
from app.domain.money import (
    InvalidAmountError,
    format_grams,
    format_inr,
    paise_to_inr,
    parse_inr_amount,
)
from app.domain.sips import (
    InvalidSipScheduleError,
    advance_due_date,
    compute_initial_schedule,
    describe_schedule,
    next_future_due_after_resume,
)
from app.infrastructure.db import transaction
from app.infrastructure.logging_config import get_trace_id, log_event
from app.infrastructure.price_provider import (
    GoldPriceProvider,
    PriceUnavailableError,
    persist_price_snapshot,
)

USER_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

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


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso_date(raw: str, *, field_name: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ApiError(
            status_code=422,
            code="invalid_date",
            detail=f"{field_name} must be a valid YYYY-MM-DD date.",
        ) from exc


def _format_sip_row(row: Any, *, executed_count: int = 0) -> dict[str, Any]:
    return {
        "sip_id": row["id"],
        "user_id": row["user_id"],
        "amount_inr": format_inr(paise_to_inr(int(row["amount_paise"]))),
        "frequency": row["frequency"],
        "start_date": row["start_date"],
        "day_of_month": row["day_of_month"],
        "next_due_date": row["next_due_date"],
        "end_date": row["end_date"],
        "instalment_count": row["instalment_count"],
        "executed_instalments_count": executed_count,
        "status": row["status"],
        "trace_id": row["trace_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@sip_router.post("/sips")
def create_sip(
    payload: CreateSipRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    settings = request.app.state.settings
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    trace_id = get_trace_id()
    logger = _logger()

    clean_key, masked_key = require_idempotency_key(
        idempotency_key, operation_label="SIP creation"
    )
    user_id = payload.user_id.strip()
    if not USER_ID_PATTERN.match(user_id):
        raise ApiError(status_code=422, code="invalid_user_id", detail="Invalid user_id format.")

    try:
        amount_inr, amount_paise = parse_inr_amount(
            payload.amount_inr,
            min_amount=settings.min_purchase_inr,
            max_amount=settings.max_txn_inr,
        )
    except InvalidAmountError as exc:
        raise ApiError(status_code=422, code="invalid_amount", detail=str(exc)) from exc

    parsed_start = _parse_iso_date(payload.start_date, field_name="start_date")
    parsed_end = (
        _parse_iso_date(payload.end_date, field_name="end_date")
        if payload.end_date is not None
        else None
    )
    today_utc = _utc_now().date()

    try:
        schedule = compute_initial_schedule(
            frequency=payload.frequency,
            start_date=parsed_start,
            today=today_utc,
            day_of_month=payload.day_of_month,
            end_date=parsed_end,
            instalment_count=payload.instalment_count,
            max_past_days=settings.past_start_max_days,
        )
    except InvalidSipScheduleError as exc:
        raise ApiError(status_code=422, code="invalid_sip_schedule", detail=str(exc)) from exc

    formatted_amount = format_inr(amount_inr)
    request_hash = compute_request_hash(
        {
            "operation": "sip_create",
            "user_id": user_id,
            "amount_inr": formatted_amount,
            "frequency": schedule.frequency,
            "start_date": schedule.start_date.isoformat(),
            "day_of_month": schedule.anchor_day_of_month,
            "end_date": parsed_end.isoformat() if parsed_end else None,
            "instalment_count": payload.instalment_count,
            "allow_duplicate": payload.allow_duplicate,
        }
    )

    warnings = ["start_date_in_past_catchup_due"] if schedule.is_past_start_catchup else []
    summary = describe_schedule(
        amount_inr=formatted_amount,
        frequency=schedule.frequency,
        anchor_day=schedule.anchor_day_of_month,
        start_date=schedule.start_date,
        is_past_start_catchup=schedule.is_past_start_catchup,
    )

    with db_lock:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
            raise ApiError(
                status_code=404,
                code="user_not_found",
                detail=f"User '{user_id}' does not exist.",
            )

        try:
            cached = check_or_store_replay(
                conn,
                user_id=user_id,
                operation="sip_create",
                idempotency_key=clean_key,
                request_hash=request_hash,
            )
        except IdempotencyConflictError as exc:
            log_event(
                logger,
                "idempotency_conflict",
                level=logging.WARNING,
                user_id=user_id,
                operation="sip_create",
                masked_idempotency_key=masked_key,
            )
            raise ApiError(status_code=409, code="idempotency_conflict", detail=str(exc)) from exc

        if cached is not None:
            cached_status, cached_body = cached
            replayed_body = dict(cached_body)
            replayed_body["replayed"] = True
            return JSONResponse(status_code=cached_status, content=replayed_body)

        if not payload.allow_duplicate:
            dup = conn.execute(
                """
                SELECT id FROM sips
                WHERE user_id = ? AND amount_paise = ? AND frequency = ?
                  AND start_date = ? AND status IN ('active', 'paused')
                  AND ((day_of_month IS NULL AND ? IS NULL) OR day_of_month = ?)
                LIMIT 1
                """,
                (
                    user_id,
                    amount_paise,
                    schedule.frequency,
                    schedule.start_date.isoformat(),
                    schedule.anchor_day_of_month,
                    schedule.anchor_day_of_month,
                ),
            ).fetchone()
            if dup is not None:
                raise ApiError(
                    status_code=409,
                    code="duplicate_sip_schedule",
                    detail=(
                        "An active or paused SIP with the same schedule already exists. "
                        "Pass allow_duplicate=true if you intend to create another."
                    ),
                    extra={"existing_sip_id": dup["id"]},
                )

        now_iso = _utc_now().isoformat()
        sip_id = f"sip_{uuid4().hex[:16]}"
        response_body: dict[str, Any] = {
            "sip_id": sip_id,
            "user_id": user_id,
            "amount_inr": formatted_amount,
            "frequency": schedule.frequency,
            "start_date": schedule.start_date.isoformat(),
            "day_of_month": schedule.anchor_day_of_month,
            "next_due_date": schedule.next_due_date.isoformat(),
            "end_date": parsed_end.isoformat() if parsed_end else None,
            "instalment_count": payload.instalment_count,
            "status": "active",
            "catchup_due": schedule.is_past_start_catchup,
            "warnings": warnings,
            "schedule_summary": summary,
            "replayed": False,
            "trace_id": trace_id,
            "created_at": now_iso,
        }

        with transaction(conn, immediate=True):
            conn.execute(
                """
                INSERT INTO sips (
                    id, user_id, amount_paise, frequency, start_date, day_of_month,
                    next_due_date, end_date, instalment_count, status, idempotency_key,
                    request_hash, trace_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)
                """,
                (
                    sip_id,
                    user_id,
                    amount_paise,
                    schedule.frequency,
                    schedule.start_date.isoformat(),
                    schedule.anchor_day_of_month,
                    schedule.next_due_date.isoformat(),
                    parsed_end.isoformat() if parsed_end else None,
                    payload.instalment_count,
                    clean_key,
                    request_hash,
                    trace_id,
                    now_iso,
                    now_iso,
                ),
            )
            save_idempotency_record(
                conn,
                user_id=user_id,
                operation="sip_create",
                idempotency_key=clean_key,
                request_hash=request_hash,
                response_status=201,
                response_body=response_body,
                resource_id=sip_id,
                created_at=now_iso,
            )

    log_event(
        logger,
        "sip_created",
        user_id=user_id,
        sip_id=sip_id,
        frequency=schedule.frequency,
        amount_inr=formatted_amount,
        past_start_catchup=schedule.is_past_start_catchup,
        masked_idempotency_key=masked_key,
    )
    return JSONResponse(status_code=201, content=response_body)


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
        _parse_iso_date(req.as_of_date, field_name="as_of_date")
        if req.as_of_date is not None
        else _utc_now().date()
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
                            (_utc_now().isoformat(), sip_id),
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
                            (_utc_now().isoformat(), sip_id),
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
            now_iso = _utc_now().isoformat()
            instalment_id = f"inst_{uuid4().hex[:16]}"
            ledger_id = f"led_{uuid4().hex[:16]}"
            inst_idem_key = f"sip:{sip_id}:{cur_due.isoformat()}"

            with db_lock:
                with transaction(conn, immediate=True):
                    fresh_sip = conn.execute(
                        "SELECT status, next_due_date FROM sips WHERE id = ?",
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


def _handle_sip_transition(
    *,
    request: Request,
    sip_id: str,
    operation: str,
    target_status: str,
    idempotency_key: str | None,
    resume_as_of: str | None = None,
) -> JSONResponse:
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    trace_id = get_trace_id()
    logger = _logger()
    clean_key, masked_key = require_idempotency_key(
        idempotency_key, operation_label=operation
    )
    clean_sip_id = sip_id.strip()

    resume_date: date | None = None
    if resume_as_of is not None:
        resume_date = _parse_iso_date(resume_as_of, field_name="as_of_date")

    req_hash = compute_request_hash(
        {
            "operation": operation,
            "sip_id": clean_sip_id,
            "as_of_date": resume_date.isoformat() if resume_date else None,
        }
    )

    with db_lock:
        sip = conn.execute("SELECT * FROM sips WHERE id = ?", (clean_sip_id,)).fetchone()
        if sip is None:
            raise ApiError(
                status_code=404,
                code="sip_not_found",
                detail=f"SIP '{clean_sip_id}' does not exist.",
            )
        user_id = sip["user_id"]

        try:
            cached = check_or_store_replay(
                conn,
                user_id=user_id,
                operation=operation,
                idempotency_key=clean_key,
                request_hash=req_hash,
            )
        except IdempotencyConflictError as exc:
            raise ApiError(status_code=409, code="idempotency_conflict", detail=str(exc)) from exc

        if cached is not None:
            cached_status, cached_body = cached
            replayed_body = dict(cached_body)
            replayed_body["replayed"] = True
            return JSONResponse(status_code=cached_status, content=replayed_body)

        cur_status = sip["status"]
        if cur_status == "cancelled" and target_status != "cancelled":
            raise ApiError(
                status_code=409,
                code="sip_cancelled",
                detail="Cancelled SIP is terminal and cannot be paused or resumed.",
            )
        if cur_status == "completed" and target_status != "completed":
            raise ApiError(
                status_code=409,
                code="sip_completed",
                detail="Completed SIP cannot transition further.",
            )

        warning: str | None = None
        new_next_due = sip["next_due_date"]
        now_iso = _utc_now().isoformat()

        if cur_status == target_status:
            warning = f"SIP is already {target_status}; no changes applied."
        else:
            if operation == "sip_resume":
                eff_resume_date = resume_date or _utc_now().date()
                new_next_due = next_future_due_after_resume(
                    current_due=date.fromisoformat(sip["next_due_date"]),
                    frequency=sip["frequency"],
                    anchor_day=sip["day_of_month"],
                    resume_date=eff_resume_date,
                ).isoformat()

            with transaction(conn, immediate=True):
                conn.execute(
                    """
                    UPDATE sips
                    SET status = ?, next_due_date = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (target_status, new_next_due, now_iso, clean_sip_id),
                )

        updated = conn.execute("SELECT * FROM sips WHERE id = ?", (clean_sip_id,)).fetchone()
        exec_count = conn.execute(
            "SELECT COUNT(*) FROM sip_instalments WHERE sip_id = ? AND status = 'executed'",
            (clean_sip_id,),
        ).fetchone()[0]
        body = _format_sip_row(updated, executed_count=exec_count)
        body["replayed"] = False
        body["trace_id"] = trace_id
        if warning is not None:
            body["warning"] = warning

        with transaction(conn, immediate=True):
            save_idempotency_record(
                conn,
                user_id=user_id,
                operation=operation,
                idempotency_key=clean_key,
                request_hash=req_hash,
                response_status=200,
                response_body=body,
                resource_id=clean_sip_id,
                created_at=now_iso,
            )

    if warning is None:
        event_name = {
            "sip_pause": "sip_paused",
            "sip_resume": "sip_resumed",
            "sip_cancel": "sip_cancelled",
        }[operation]
        log_event(
            logger,
            event_name,
            user_id=user_id,
            sip_id=clean_sip_id,
            next_due_date=new_next_due,
            masked_idempotency_key=masked_key,
        )
    return JSONResponse(status_code=200, content=body)


@sip_router.post("/sips/{sip_id}/pause")
def pause_sip(
    sip_id: str,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    return _handle_sip_transition(
        request=request,
        sip_id=sip_id,
        operation="sip_pause",
        target_status="paused",
        idempotency_key=idempotency_key,
    )


@sip_router.post("/sips/{sip_id}/resume")
def resume_sip(
    sip_id: str,
    request: Request,
    payload: ResumeSipRequest | None = Body(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    return _handle_sip_transition(
        request=request,
        sip_id=sip_id,
        operation="sip_resume",
        target_status="active",
        idempotency_key=idempotency_key,
        resume_as_of=payload.as_of_date if payload else None,
    )


@sip_router.post("/sips/{sip_id}/cancel")
def cancel_sip(
    sip_id: str,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    return _handle_sip_transition(
        request=request,
        sip_id=sip_id,
        operation="sip_cancel",
        target_status="cancelled",
        idempotency_key=idempotency_key,
    )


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
        _format_sip_row(row, executed_count=int(row["executed_count"]))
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
