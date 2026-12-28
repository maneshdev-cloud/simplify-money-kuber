from decimal import Decimal

import pytest

from app.domain.idempotency import (
    IdempotencyConflictError,
    check_or_store_replay,
    compute_request_hash,
    save_idempotency_record,
)
from app.infrastructure.db import connect_sqlite, init_db


def test_compute_request_hash_is_order_independent():
    h1 = compute_request_hash({"user_id": "u1", "amount_inr": "500.00", "op": "purchase"})
    h2 = compute_request_hash({"op": "purchase", "amount_inr": "500.00", "user_id": "u1"})
    assert h1 == h2
    assert len(h1) == 64


def test_compute_request_hash_serializes_decimal_deterministically():
    h1 = compute_request_hash({"amount_inr": Decimal("500.00")})
    h2 = compute_request_hash({"amount_inr": "500.00"})
    assert h1 == h2


def test_idempotency_replay_and_conflict_detection(tmp_path):
    conn = connect_sqlite(str(tmp_path / "idem_domain.db"))
    init_db(conn)
    conn.execute(
        "INSERT INTO users (id, display_name, created_at) "
        "VALUES ('u1', 'Manesh', '2026-12-28T00:00:00Z')"
    )
    req_hash = compute_request_hash({"user_id": "u1", "amount_paise": 50000})

    assert (
        check_or_store_replay(
            conn,
            user_id="u1",
            operation="purchase",
            idempotency_key="k-1",
            request_hash=req_hash,
        )
        is None
    )

    save_idempotency_record(
        conn,
        user_id="u1",
        operation="purchase",
        idempotency_key="k-1",
        request_hash=req_hash,
        response_status=201,
        response_body={"purchase_id": "pur_1", "amount_inr": "500.00"},
        resource_id="pur_1",
        created_at="2026-12-28T00:00:00Z",
    )

    replayed = check_or_store_replay(
        conn,
        user_id="u1",
        operation="purchase",
        idempotency_key="k-1",
        request_hash=req_hash,
    )
    assert replayed == (201, {"purchase_id": "pur_1", "amount_inr": "500.00"})

    different_hash = compute_request_hash({"user_id": "u1", "amount_paise": 75000})
    with pytest.raises(IdempotencyConflictError):
        check_or_store_replay(
            conn,
            user_id="u1",
            operation="purchase",
            idempotency_key="k-1",
            request_hash=different_hash,
        )
    conn.close()


def test_same_idempotency_key_across_different_users_is_isolated(tmp_path):
    conn = connect_sqlite(str(tmp_path / "idem_iso.db"))
    init_db(conn)
    conn.execute(
        "INSERT INTO users (id, display_name, created_at) "
        "VALUES ('u1', 'User One', '2026-12-28T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO users (id, display_name, created_at) "
        "VALUES ('u2', 'User Two', '2026-12-28T00:00:00Z')"
    )
    save_idempotency_record(
        conn,
        user_id="u1",
        operation="purchase",
        idempotency_key="shared-key",
        request_hash="h1",
        response_status=201,
        response_body={"purchase_id": "pur_u1"},
        resource_id="pur_u1",
        created_at="2026-12-28T00:00:00Z",
    )
    assert (
        check_or_store_replay(
            conn,
            user_id="u2",
            operation="purchase",
            idempotency_key="shared-key",
            request_hash="h2",
        )
        is None
    )
    conn.close()
