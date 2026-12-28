import io
import json
import logging
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.infrastructure.db import connect_sqlite
from app.main import create_app


def _make_client(tmp_path, *, mode: str = "fixed_demo") -> tuple[TestClient, str]:
    db_path = str(tmp_path / "api_stage1.db")
    settings = Settings(
        database_path=db_path,
        price_provider_mode=mode,
        demo_gold_price_per_gram_inr=Decimal("7500.00"),
        log_level="INFO",
    )
    app = create_app(settings)
    return TestClient(app), db_path


def test_health_endpoint_returns_ok_and_trace_header(tmp_path):
    client, _ = _make_client(tmp_path)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["price_provider_mode"] == "fixed_demo"
    assert body["trace_id"] == resp.headers["X-Trace-Id"]


def test_create_and_fetch_user_idempotently(tmp_path):
    client, _ = _make_client(tmp_path)
    r1 = client.post("/users", json={"user_id": "manesh-01", "display_name": "Manesh"})
    assert r1.status_code == 201
    assert r1.json()["user_id"] == "manesh-01"
    assert r1.json()["display_name"] == "Manesh"

    r2 = client.post("/users", json={"user_id": "manesh-01", "display_name": "Manesh"})
    assert r2.status_code == 200
    assert r2.json()["user_id"] == "manesh-01"


def test_purchase_requires_idempotency_key_and_writes_no_rows_when_missing(tmp_path):
    client, db_path = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    resp = client.post("/purchases", json={"user_id": "u1", "amount_inr": "500.00"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "missing_idempotency_key"

    conn = connect_sqlite(db_path)
    assert conn.execute("SELECT COUNT(*) FROM purchases").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0] == 0
    conn.close()


def test_purchase_idempotent_replay_and_conflict_no_double_charge(tmp_path):
    client, db_path = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    first = client.post(
        "/purchases",
        headers={"Idempotency-Key": "buy-secret-key-9988"},
        json={"user_id": "u1", "amount_inr": "500.00"},
    )
    assert first.status_code == 201
    first_body = first.json()
    assert first_body["amount_inr"] == "500.00"
    assert first_body["gold_price_per_gram_inr"] == "7500.00"
    assert first_body["gold_quantity_grams"] == "0.0667"
    assert first_body["price_source"] == "fixed_demo"
    assert first_body["status"] == "completed"
    assert first_body["replayed"] is False

    replay = client.post(
        "/purchases",
        headers={"Idempotency-Key": "buy-secret-key-9988"},
        json={"user_id": "u1", "amount_inr": "500.00"},
    )
    assert replay.status_code == 201
    replay_body = replay.json()
    assert replay_body["purchase_id"] == first_body["purchase_id"]
    assert replay_body["gold_quantity_grams"] == "0.0667"
    assert replay_body["replayed"] is True

    conflict = client.post(
        "/purchases",
        headers={"Idempotency-Key": "buy-secret-key-9988"},
        json={"user_id": "u1", "amount_inr": "600.00"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    conn = connect_sqlite(db_path)
    assert conn.execute("SELECT COUNT(*) FROM purchases").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0] == 1
    conn.close()


def test_ledger_returns_chronological_entries_decimal_strings_and_masked_key(tmp_path):
    client, _ = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    client.post(
        "/purchases",
        headers={"Idempotency-Key": "secret-purchase-112233"},
        json={"user_id": "u1", "amount_inr": "500.00"},
    )
    client.post(
        "/purchases",
        headers={"Idempotency-Key": "secret-purchase-445566"},
        json={"user_id": "u1", "amount_inr": "333.33"},
    )

    ledger_resp = client.get("/users/u1/ledger")
    assert ledger_resp.status_code == 200
    body = ledger_resp.json()
    assert len(body["entries"]) == 2
    assert body["entries"][0]["amount_inr"] == "500.00"
    assert body["entries"][0]["gold_quantity_grams"] == "0.0667"
    assert body["entries"][0]["idempotency_key_masked"] != "secret-purchase-112233"
    assert "112233" not in body["entries"][0]["idempotency_key_masked"]
    assert body["entries"][1]["amount_inr"] == "333.33"
    assert body["entries"][1]["gold_quantity_grams"] == "0.0444"
    assert body["summary"]["total_invested_inr"] == "833.33"
    assert body["summary"]["total_gold_grams"] == "0.1111"
    assert body["summary"]["entry_count"] == 2


def test_failing_price_provider_fails_closed_with_zero_ledger_rows(tmp_path):
    client, db_path = _make_client(tmp_path, mode="failing")
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    resp = client.post(
        "/purchases",
        headers={"Idempotency-Key": "fail-safe-key-1"},
        json={"user_id": "u1", "amount_inr": "500.00"},
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == "price_unavailable"

    conn = connect_sqlite(db_path)
    assert conn.execute("SELECT COUNT(*) FROM purchases").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM idempotency_records").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize(
    "bad_amount",
    ["0", "-5000", "333.333", "0.50", "100000000000", 19.99, "abc"],
)
def test_invalid_purchase_amounts_are_rejected_without_ledger_entries(tmp_path, bad_amount):
    client, db_path = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    resp = client.post(
        "/purchases",
        headers={"Idempotency-Key": "bad-amt-1"},
        json={"user_id": "u1", "amount_inr": bad_amount},
    )
    assert resp.status_code == 422

    conn = connect_sqlite(db_path)
    assert conn.execute("SELECT COUNT(*) FROM purchases").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0] == 0
    conn.close()


def test_structured_json_logs_share_trace_id_and_mask_idempotency_key(tmp_path):
    stream = io.StringIO()
    kuber_logger = logging.getLogger("kuber")
    handler = logging.StreamHandler(stream)
    from app.infrastructure.logging_config import JsonLogFormatter

    handler.setFormatter(JsonLogFormatter())
    kuber_logger.addHandler(handler)
    try:
        client, _ = _make_client(tmp_path)
        client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})
        resp = client.post(
            "/purchases",
            headers={
                "Idempotency-Key": "super-secret-idem-token-xyz",
                "X-Trace-Id": "trace-demo-777",
            },
            json={"user_id": "u1", "amount_inr": "500.00"},
        )
        assert resp.status_code == 201
        assert resp.headers["X-Trace-Id"] == "trace-demo-777"
    finally:
        kuber_logger.removeHandler(handler)

    log_lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    trace_events = [entry for entry in log_lines if entry.get("trace_id") == "trace-demo-777"]
    event_names = {entry["event"] for entry in trace_events}
    assert {
        "request_received",
        "price_fetch_started",
        "price_fetch_succeeded",
        "purchase_created",
        "ledger_entry_created",
        "response_sent",
    }.issubset(event_names)
    raw_log_text = stream.getvalue()
    assert "super-secret-idem-token-xyz" not in raw_log_text
