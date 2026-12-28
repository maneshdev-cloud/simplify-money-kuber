"""Shared transactional domain operations reused by REST routes and Chat execution."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from app.api.errors import ApiError
from app.config import Settings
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
    compute_initial_schedule,
    describe_schedule,
    next_future_due_after_resume,
)
from app.infrastructure.db import transaction
from app.infrastructure.logging_config import log_event, mask_idempotency_key
from app.infrastructure.price_provider import (
    GoldPriceProvider,
    PriceUnavailableError,
    persist_price_snapshot,
)

USER_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _logger() -> logging.Logger:
    return logging.getLogger("kuber")


def parse_iso_date(raw: str, *, field_name: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ApiError(
            status_code=422,
            code="invalid_date",
            detail=f"{field_name} must be a valid YYYY-MM-DD date.",
        ) from exc


def format_sip_row(row: Any, *, executed_count: int = 0) -> dict[str, Any]:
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


def execute_purchase_operation(
    *,
    conn: sqlite3.Connection,
    db_lock: threading.RLock,
    settings: Settings,
    price_provider: GoldPriceProvider,
    user_id: str,
    raw_amount: Any,
    idempotency_key: str,
    trace_id: str,
) -> tuple[int, dict[str, Any]]:
    """Validate, idempotently resolve, price, and record a gold purchase + ledger entry."""
    logger = _logger()
    clean_user_id = user_id.strip()
    if not USER_ID_PATTERN.match(clean_user_id):
        raise ApiError(status_code=422, code="invalid_user_id", detail="Invalid user_id format.")

    masked_key = mask_idempotency_key(idempotency_key)
    try:
        amount_inr, amount_paise = parse_inr_amount(
            raw_amount,
            min_amount=settings.min_purchase_inr,
            max_amount=settings.max_txn_inr,
        )
    except InvalidAmountError as exc:
        raise ApiError(status_code=422, code="invalid_amount", detail=str(exc)) from exc

    request_hash = compute_request_hash(
        {
            "operation": "purchase",
            "user_id": clean_user_id,
            "amount_inr": format_inr(amount_inr),
        }
    )

    with db_lock:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (clean_user_id,)).fetchone() is None:
            raise ApiError(
                status_code=404,
                code="user_not_found",
                detail=f"User '{clean_user_id}' does not exist.",
            )

        try:
            cached = check_or_store_replay(
                conn,
                user_id=clean_user_id,
                operation="purchase",
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
        except IdempotencyConflictError as exc:
            log_event(
                logger,
                "idempotency_conflict",
                level=logging.WARNING,
                user_id=clean_user_id,
                operation="purchase",
                masked_idempotency_key=masked_key,
            )
            raise ApiError(status_code=409, code="idempotency_conflict", detail=str(exc)) from exc

        if cached is not None:
            cached_status, cached_body = cached
            log_event(
                logger,
                "purchase_duplicate_replayed",
                user_id=clean_user_id,
                purchase_id=cached_body.get("purchase_id"),
                masked_idempotency_key=masked_key,
            )
            replayed_body = dict(cached_body)
            replayed_body["replayed"] = True
            return cached_status, replayed_body

    log_event(
        logger,
        "price_fetch_started",
        user_id=clean_user_id,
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
            user_id=clean_user_id,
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
        user_id=clean_user_id,
        price_per_gram_inr=format_inr(quote.price_per_gram_inr),
        price_source=quote.source,
        is_fallback=quote.is_fallback,
    )

    gold_calc = calculate_gold_quantity(amount_inr, quote.price_per_gram_inr)
    now_iso = utc_now().isoformat()
    purchase_id = f"pur_{uuid4().hex[:16]}"
    ledger_id = f"led_{uuid4().hex[:16]}"

    response_body: dict[str, Any] = {
        "purchase_id": purchase_id,
        "user_id": clean_user_id,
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
                    user_id=clean_user_id,
                    operation="purchase",
                    idempotency_key=idempotency_key,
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
                return cached_status, replayed_body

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
                    clean_user_id,
                    amount_paise,
                    response_body["amount_inr"],
                    response_body["gold_quantity_grams"],
                    response_body["gold_price_per_gram_inr"],
                    quote.snapshot_id,
                    quote.source,
                    quote.fetched_at,
                    idempotency_key,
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
                    clean_user_id,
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
                user_id=clean_user_id,
                operation="purchase",
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response_status=201,
                response_body=response_body,
                resource_id=purchase_id,
                created_at=now_iso,
            )

    log_event(
        logger,
        "purchase_created",
        user_id=clean_user_id,
        purchase_id=purchase_id,
        amount_inr=response_body["amount_inr"],
        gold_quantity_grams=response_body["gold_quantity_grams"],
        masked_idempotency_key=masked_key,
    )
    log_event(
        logger,
        "ledger_entry_created",
        user_id=clean_user_id,
        ledger_id=ledger_id,
        entry_type="purchase",
        source_id=purchase_id,
    )
    return 201, response_body


def execute_sip_create_operation(
    *,
    conn: sqlite3.Connection,
    db_lock: threading.RLock,
    settings: Settings,
    user_id: str,
    raw_amount: Any,
    frequency: str,
    start_date: str,
    day_of_month: int | None,
    end_date: str | None,
    instalment_count: int | None,
    allow_duplicate: bool,
    idempotency_key: str,
    trace_id: str,
) -> tuple[int, dict[str, Any]]:
    """Validate and idempotently create an active SIP schedule."""
    logger = _logger()
    clean_user_id = user_id.strip()
    if not USER_ID_PATTERN.match(clean_user_id):
        raise ApiError(status_code=422, code="invalid_user_id", detail="Invalid user_id format.")

    masked_key = mask_idempotency_key(idempotency_key)
    try:
        amount_inr, amount_paise = parse_inr_amount(
            raw_amount,
            min_amount=settings.min_purchase_inr,
            max_amount=settings.max_txn_inr,
        )
    except InvalidAmountError as exc:
        raise ApiError(status_code=422, code="invalid_amount", detail=str(exc)) from exc

    parsed_start = parse_iso_date(start_date, field_name="start_date")
    parsed_end = parse_iso_date(end_date, field_name="end_date") if end_date is not None else None

    try:
        schedule = compute_initial_schedule(
            frequency=frequency,
            start_date=parsed_start,
            today=utc_now().date(),
            day_of_month=day_of_month,
            end_date=parsed_end,
            instalment_count=instalment_count,
            max_past_days=settings.past_start_max_days,
        )
    except InvalidSipScheduleError as exc:
        raise ApiError(status_code=422, code="invalid_sip_schedule", detail=str(exc)) from exc

    formatted_amount = format_inr(amount_inr)
    request_hash = compute_request_hash(
        {
            "operation": "sip_create",
            "user_id": clean_user_id,
            "amount_inr": formatted_amount,
            "frequency": schedule.frequency,
            "start_date": schedule.start_date.isoformat(),
            "day_of_month": schedule.anchor_day_of_month,
            "end_date": parsed_end.isoformat() if parsed_end else None,
            "instalment_count": instalment_count,
            "allow_duplicate": allow_duplicate,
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
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (clean_user_id,)).fetchone() is None:
            raise ApiError(
                status_code=404,
                code="user_not_found",
                detail=f"User '{clean_user_id}' does not exist.",
            )

        try:
            cached = check_or_store_replay(
                conn,
                user_id=clean_user_id,
                operation="sip_create",
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
        except IdempotencyConflictError as exc:
            log_event(
                logger,
                "idempotency_conflict",
                level=logging.WARNING,
                user_id=clean_user_id,
                operation="sip_create",
                masked_idempotency_key=masked_key,
            )
            raise ApiError(status_code=409, code="idempotency_conflict", detail=str(exc)) from exc

        if cached is not None:
            cached_status, cached_body = cached
            replayed_body = dict(cached_body)
            replayed_body["replayed"] = True
            return cached_status, replayed_body

        if not allow_duplicate:
            dup = conn.execute(
                """
                SELECT id FROM sips
                WHERE user_id = ? AND amount_paise = ? AND frequency = ?
                  AND start_date = ? AND status IN ('active', 'paused')
                  AND ((day_of_month IS NULL AND ? IS NULL) OR day_of_month = ?)
                LIMIT 1
                """,
                (
                    clean_user_id,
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

        now_iso = utc_now().isoformat()
        sip_id = f"sip_{uuid4().hex[:16]}"
        response_body: dict[str, Any] = {
            "sip_id": sip_id,
            "user_id": clean_user_id,
            "amount_inr": formatted_amount,
            "frequency": schedule.frequency,
            "start_date": schedule.start_date.isoformat(),
            "day_of_month": schedule.anchor_day_of_month,
            "next_due_date": schedule.next_due_date.isoformat(),
            "end_date": parsed_end.isoformat() if parsed_end else None,
            "instalment_count": instalment_count,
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
                    clean_user_id,
                    amount_paise,
                    schedule.frequency,
                    schedule.start_date.isoformat(),
                    schedule.anchor_day_of_month,
                    schedule.next_due_date.isoformat(),
                    parsed_end.isoformat() if parsed_end else None,
                    instalment_count,
                    idempotency_key,
                    request_hash,
                    trace_id,
                    now_iso,
                    now_iso,
                ),
            )
            save_idempotency_record(
                conn,
                user_id=clean_user_id,
                operation="sip_create",
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response_status=201,
                response_body=response_body,
                resource_id=sip_id,
                created_at=now_iso,
            )

    log_event(
        logger,
        "sip_created",
        user_id=clean_user_id,
        sip_id=sip_id,
        frequency=schedule.frequency,
        amount_inr=formatted_amount,
        past_start_catchup=schedule.is_past_start_catchup,
        masked_idempotency_key=masked_key,
    )
    return 201, response_body


def execute_sip_transition_operation(
    *,
    conn: sqlite3.Connection,
    db_lock: threading.RLock,
    sip_id: str,
    operation: str,
    target_status: str,
    idempotency_key: str,
    trace_id: str,
    resume_as_of: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Apply an idempotent pause, resume, or terminal cancel transition to a SIP."""
    logger = _logger()
    clean_sip_id = sip_id.strip()
    masked_key = mask_idempotency_key(idempotency_key)
    resume_date = (
        parse_iso_date(resume_as_of, field_name="as_of_date")
        if resume_as_of is not None
        else None
    )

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
                idempotency_key=idempotency_key,
                request_hash=req_hash,
            )
        except IdempotencyConflictError as exc:
            raise ApiError(status_code=409, code="idempotency_conflict", detail=str(exc)) from exc

        if cached is not None:
            cached_status, cached_body = cached
            replayed_body = dict(cached_body)
            replayed_body["replayed"] = True
            return cached_status, replayed_body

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
        now_iso = utc_now().isoformat()

        if cur_status == target_status:
            warning = f"SIP is already {target_status}; no changes applied."
        else:
            if operation == "sip_resume":
                eff_resume_date = resume_date or utc_now().date()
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
        body = format_sip_row(updated, executed_count=exec_count)
        body["replayed"] = False
        body["trace_id"] = trace_id
        if warning is not None:
            body["warning"] = warning

        with transaction(conn, immediate=True):
            save_idempotency_record(
                conn,
                user_id=user_id,
                operation=operation,
                idempotency_key=idempotency_key,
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
    return 200, body
