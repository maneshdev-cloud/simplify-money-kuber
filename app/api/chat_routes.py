"""FastAPI Stage 3 conversation route wiring safety planner with idempotent actions."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.errors import ApiError
from app.domain.conversation import ConversationTurnInput, classify_and_plan_turn
from app.domain.idempotency import (
    IdempotencyConflictError,
    check_or_store_replay,
    compute_request_hash,
    save_idempotency_record,
)
from app.domain.safety import contains_guaranteed_claims, sanitize_untrusted_text
from app.domain.services import (
    USER_ID_PATTERN,
    execute_purchase_operation,
    execute_sip_create_operation,
    execute_sip_transition_operation,
    format_sip_row,
    utc_now,
)
from app.infrastructure.db import transaction
from app.infrastructure.logging_config import get_trace_id, log_event, mask_idempotency_key
from app.infrastructure.price_provider import GoldPriceProvider, PriceUnavailableError

chat_router = APIRouter()


class ChatRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=128)


def _logger() -> logging.Logger:
    return logging.getLogger("kuber")


def _execute_confirmed_action(
    *,
    request: Request,
    user_id: str,
    conversation_id: str,
    action: dict[str, Any],
    action_key: str,
    trace_id: str,
) -> tuple[str, str, str, dict[str, Any] | None]:
    """Dispatch an approved chat action through canonical service helpers."""
    action_type = action["type"]
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    settings = request.app.state.settings
    price_provider: GoldPriceProvider = request.app.state.price_provider

    if action_type == "purchase":
        _, result = execute_purchase_operation(
            conn=conn,
            db_lock=db_lock,
            settings=settings,
            price_provider=price_provider,
            user_id=user_id,
            raw_amount=action["amount_inr"],
            idempotency_key=action_key,
            trace_id=trace_id,
        )
        text = (
            f"Purchase complete! ID: {result['purchase_id']}. Charged Rs {result['amount_inr']} "
            f"at Rs {result['gold_price_per_gram_inr']}/g for {result['gold_quantity_grams']} g "
            f"digital gold (trace_id: {result['trace_id']})."
        )
        return "purchase_created", "complete", text, result

    if action_type == "sip_create":
        _, result = execute_sip_create_operation(
            conn=conn,
            db_lock=db_lock,
            settings=settings,
            user_id=user_id,
            raw_amount=action["amount_inr"],
            frequency=action["frequency"],
            start_date=action["start_date"],
            day_of_month=action.get("day_of_month"),
            end_date=action.get("end_date"),
            instalment_count=action.get("instalment_count"),
            allow_duplicate=bool(action.get("allow_duplicate", False)),
            idempotency_key=action_key,
            trace_id=trace_id,
        )
        text = (
            f"SIP created! ID: {result['sip_id']} ({result['frequency']}, "
            f"Rs {result['amount_inr']}, next due {result['next_due_date']}, "
            f"trace_id: {result['trace_id']})."
        )
        return "sip_created", "complete", text, result

    if action_type in ("sip_pause", "sip_cancel"):
        operation = action_type
        target_status = "paused" if action_type == "sip_pause" else "cancelled"
        _, result = execute_sip_transition_operation(
            conn=conn,
            db_lock=db_lock,
            sip_id=action["sip_id"],
            operation=operation,
            target_status=target_status,
            idempotency_key=action_key,
            trace_id=trace_id,
        )
        done_label = "sip_paused" if action_type == "sip_pause" else "sip_cancelled"
        text = (
            f"SIP {result['sip_id']} is now {result['status']} "
            f"(next due: {result['next_due_date']}, trace_id: {trace_id})."
        )
        return done_label, "complete", text, result

    return "unsupported_action", "none", "Requested action is not permitted.", None


@chat_router.post("/chat")
def post_chat(
    payload: ChatRequest,
    request: Request,
    header_idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    settings = request.app.state.settings
    conn = request.app.state.db_conn
    db_lock = request.app.state.db_lock
    price_provider: GoldPriceProvider = request.app.state.price_provider
    trace_id = get_trace_id()
    logger = _logger()

    clean_user_id = payload.user_id.strip()
    if not USER_ID_PATTERN.match(clean_user_id):
        raise ApiError(status_code=422, code="invalid_user_id", detail="Invalid user_id format.")

    effective_idem = (payload.idempotency_key or header_idempotency_key or "").strip() or None
    if effective_idem is not None and len(effective_idem) > 128:
        raise ApiError(
            status_code=400,
            code="invalid_idempotency_key",
            detail="idempotency_key must be at most 128 characters.",
        )
    masked_key = mask_idempotency_key(effective_idem)

    req_hash = compute_request_hash(
        {
            "operation": "chat_turn",
            "user_id": clean_user_id,
            "conversation_id": (payload.conversation_id or "").strip(),
            "message": payload.message.strip(),
        }
    )

    with db_lock:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (clean_user_id,)).fetchone() is None:
            raise ApiError(
                status_code=404,
                code="user_not_found",
                detail=f"User '{clean_user_id}' does not exist.",
            )

        if effective_idem is not None:
            try:
                cached = check_or_store_replay(
                    conn,
                    user_id=clean_user_id,
                    operation="chat_turn",
                    idempotency_key=effective_idem,
                    request_hash=req_hash,
                )
            except IdempotencyConflictError as exc:
                raise ApiError(
                    status_code=409,
                    code="idempotency_conflict",
                    detail=str(exc),
                ) from exc

            if cached is not None:
                cached_status, cached_body = cached
                replayed = dict(cached_body)
                replayed["replayed"] = True
                log_event(
                    logger,
                    "chat_duplicate_replayed",
                    user_id=clean_user_id,
                    conversation_id=replayed.get("conversation_id"),
                    masked_idempotency_key=masked_key,
                )
                return JSONResponse(status_code=cached_status, content=replayed)

        conv_created = False
        if payload.conversation_id:
            conv_id = payload.conversation_id.strip()
            conv_row = conn.execute(
                "SELECT id, state_json FROM conversations WHERE id = ? AND user_id = ?",
                (conv_id, clean_user_id),
            ).fetchone()
            if conv_row is None:
                raise ApiError(
                    status_code=404,
                    code="conversation_not_found",
                    detail=f"Conversation '{conv_id}' not found for user '{clean_user_id}'.",
                )
            state_data = json.loads(conv_row["state_json"] or "{}")
        else:
            conv_id = f"conv_{uuid4().hex[:16]}"
            state_data = {}
            conv_created = True

        active_rows = conn.execute(
            "SELECT * FROM sips WHERE user_id = ? AND status = 'active' ORDER BY created_at ASC",
            (clean_user_id,),
        ).fetchall()
        paused_rows = conn.execute(
            "SELECT * FROM sips WHERE user_id = ? AND status = 'paused' ORDER BY created_at ASC",
            (clean_user_id,),
        ).fetchall()
        active_sips = [format_sip_row(r) for r in active_rows]
        paused_sips = [format_sip_row(r) for r in paused_rows]

        try:
            quote = price_provider.get_quote(conn)
        except PriceUnavailableError:
            quote = None

    plan = classify_and_plan_turn(
        ConversationTurnInput(
            user_id=clean_user_id,
            message=payload.message,
            price_per_gram_inr=quote.price_per_gram_inr if quote else None,
            price_source=quote.source if quote else None,
            price_timestamp=quote.fetched_at if quote else None,
            min_purchase_inr=settings.min_purchase_inr,
            max_txn_inr=settings.max_txn_inr,
            pending_action=state_data.get("pending_action"),
            active_sips=active_sips,
            paused_sips=paused_sips,
            today=utc_now().date(),
        )
    )

    action_taken = plan.action_taken
    next_step = plan.next_step
    response_text = plan.response_text
    next_pending = plan.pending_action
    execution_result: dict[str, Any] | None = None
    user_msg_id = f"msg_{uuid4().hex[:16]}"
    assistant_msg_id = f"msg_{uuid4().hex[:16]}"

    if plan.execute_action is not None:
        action_key = effective_idem or f"chat:{conv_id}:{user_msg_id}:{plan.execute_action['type']}"
        try:
            action_taken, next_step, response_text, execution_result = _execute_confirmed_action(
                request=request,
                user_id=clean_user_id,
                conversation_id=conv_id,
                action=plan.execute_action,
                action_key=action_key,
                trace_id=trace_id,
            )
            next_pending = None
        except ApiError as exc:
            action_taken = exc.code
            next_step = "retry_or_adjust"
            response_text = f"Could not complete action ({exc.code}): {exc.detail} No charge made."
            execution_result = None
            next_pending = None

    if contains_guaranteed_claims(response_text):
        response_text = (
            "Gold prices fluctuate and returns cannot be guaranteed. I can share current rates "
            "or run a small quote if you would like."
        )

    now_iso = utc_now().isoformat()
    new_state_json = json.dumps({"pending_action": next_pending}, ensure_ascii=False)
    safe_user_content = sanitize_untrusted_text(payload.message, max_len=2000)

    response_body: dict[str, Any] = {
        "conversation_id": conv_id,
        "intent": plan.intent,
        "language": plan.language,
        "response_text": response_text,
        "action_taken": action_taken,
        "next_step": next_step,
        "extracted_entities": plan.extracted_entities,
        "execution_result": execution_result,
        "replayed": False,
        "trace_id": trace_id,
    }

    with db_lock:
        with transaction(conn, immediate=True):
            if conv_created:
                conn.execute(
                    """
                    INSERT INTO conversations (
                        id, user_id, status, state_json, created_at, updated_at
                    ) VALUES (?, ?, 'active', ?, ?, ?)
                    """,
                    (conv_id, clean_user_id, new_state_json, now_iso, now_iso),
                )
            else:
                conn.execute(
                    "UPDATE conversations SET state_json = ?, updated_at = ? WHERE id = ?",
                    (new_state_json, now_iso, conv_id),
                )

            conn.execute(
                """
                INSERT INTO messages (
                    id, conversation_id, role, content, intent, trace_id, created_at
                ) VALUES (?, ?, 'user', ?, ?, ?, ?)
                """,
                (user_msg_id, conv_id, safe_user_content, plan.intent, trace_id, now_iso),
            )
            conn.execute(
                """
                INSERT INTO messages (
                    id, conversation_id, role, content, intent, trace_id, created_at
                ) VALUES (?, ?, 'assistant', ?, ?, ?, ?)
                """,
                (assistant_msg_id, conv_id, response_text, plan.intent, trace_id, now_iso),
            )

            if effective_idem is not None:
                save_idempotency_record(
                    conn,
                    user_id=clean_user_id,
                    operation="chat_turn",
                    idempotency_key=effective_idem,
                    request_hash=req_hash,
                    response_status=200,
                    response_body=response_body,
                    resource_id=conv_id,
                    created_at=now_iso,
                )

    log_event(
        logger,
        "intent_classified",
        user_id=clean_user_id,
        conversation_id=conv_id,
        intent=plan.intent,
        language=plan.language,
        action_taken=action_taken,
        next_step=next_step,
        masked_idempotency_key=masked_key,
    )
    return JSONResponse(status_code=200, content=response_body)
