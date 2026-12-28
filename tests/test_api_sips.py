from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from app.config import Settings
from app.infrastructure.db import connect_sqlite
from app.main import create_app


def _make_client(tmp_path, *, mode: str = "fixed_demo") -> tuple[TestClient, str]:
    db_path = str(tmp_path / "api_sips.db")
    settings = Settings(
        database_path=db_path,
        price_provider_mode=mode,
        demo_gold_price_per_gram_inr=Decimal("7500.00"),
        log_level="INFO",
    )
    app = create_app(settings)
    return TestClient(app), db_path


def test_create_sip_idempotency_replay_conflict_and_duplicate_guard(tmp_path):
    client, db_path = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    payload = {
        "user_id": "u1",
        "amount_inr": "500.00",
        "frequency": "monthly",
        "start_date": "2026-01-31",
    }
    r1 = client.post("/sips", headers={"Idempotency-Key": "sip-k1"}, json=payload)
    assert r1.status_code == 201
    b1 = r1.json()
    assert b1["status"] == "active"
    assert b1["amount_inr"] == "500.00"
    assert b1["day_of_month"] == 31
    assert b1["next_due_date"] == "2026-01-31"
    assert b1["replayed"] is False

    r_replay = client.post("/sips", headers={"Idempotency-Key": "sip-k1"}, json=payload)
    assert r_replay.status_code == 201
    assert r_replay.json()["sip_id"] == b1["sip_id"]
    assert r_replay.json()["replayed"] is True

    r_conflict = client.post(
        "/sips",
        headers={"Idempotency-Key": "sip-k1"},
        json={**payload, "amount_inr": "1000.00"},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["code"] == "idempotency_conflict"

    r_accidental_dup = client.post("/sips", headers={"Idempotency-Key": "sip-k2"}, json=payload)
    assert r_accidental_dup.status_code == 409
    assert r_accidental_dup.json()["code"] == "duplicate_sip_schedule"
    assert r_accidental_dup.json()["existing_sip_id"] == b1["sip_id"]

    r_allowed_second = client.post(
        "/sips",
        headers={"Idempotency-Key": "sip-k3"},
        json={**payload, "allow_duplicate": True},
    )
    assert r_allowed_second.status_code == 201
    assert r_allowed_second.json()["sip_id"] != b1["sip_id"]

    conn = connect_sqlite(db_path)
    assert conn.execute("SELECT COUNT(*) FROM sips WHERE user_id = 'u1'").fetchone()[0] == 2
    conn.close()


def test_monthly_sip_31st_executes_without_feb_drift_and_is_idempotent(tmp_path):
    client, db_path = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    create_resp = client.post(
        "/sips",
        headers={"Idempotency-Key": "m31-key"},
        json={
            "user_id": "u1",
            "amount_inr": "500.00",
            "frequency": "monthly",
            "start_date": "2026-01-31",
            "day_of_month": 31,
        },
    )
    assert create_resp.status_code == 201
    sip_id = create_resp.json()["sip_id"]

    ex_jan = client.post(
        "/sips/execute-due",
        json={"as_of_date": "2026-01-31", "sip_id": sip_id},
    )
    assert ex_jan.status_code == 200
    assert ex_jan.json()["executed_count"] == 1
    assert ex_jan.json()["executed_instalments"][0]["scheduled_date"] == "2026-01-31"

    ex_jan_repeat = client.post(
        "/sips/execute-due",
        json={"as_of_date": "2026-01-31", "sip_id": sip_id},
    )
    assert ex_jan_repeat.status_code == 200
    assert ex_jan_repeat.json()["executed_count"] == 0

    sips_after_jan = client.get("/users/u1/sips").json()["sips"]
    assert sips_after_jan[0]["next_due_date"] == "2026-02-28"

    ex_feb = client.post(
        "/sips/execute-due",
        json={"as_of_date": "2026-02-28", "sip_id": sip_id},
    )
    assert ex_feb.status_code == 200
    assert ex_feb.json()["executed_count"] == 1
    assert ex_feb.json()["executed_instalments"][0]["scheduled_date"] == "2026-02-28"

    sips_after_feb = client.get("/users/u1/sips").json()["sips"]
    assert sips_after_feb[0]["next_due_date"] == "2026-03-31"

    ex_mar = client.post(
        "/sips/execute-due",
        json={"as_of_date": "2026-03-31", "sip_id": sip_id},
    )
    assert ex_mar.status_code == 200
    assert ex_mar.json()["executed_instalments"][0]["scheduled_date"] == "2026-03-31"

    ledger = client.get("/users/u1/ledger").json()
    assert ledger["summary"]["entry_count"] == 3
    assert ledger["summary"]["total_invested_inr"] == "1500.00"
    assert ledger["summary"]["total_gold_grams"] == "0.2001"

    conn = connect_sqlite(db_path)
    assert conn.execute("SELECT COUNT(*) FROM sip_instalments").fetchone()[0] == 3
    conn.close()


def test_daily_sip_catchup_and_weekly_sip_starting_yesterday(tmp_path):
    client, _ = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    daily_resp = client.post(
        "/sips",
        headers={"Idempotency-Key": "daily-1"},
        json={
            "user_id": "u1",
            "amount_inr": "100.00",
            "frequency": "daily",
            "start_date": "2026-12-01",
            "instalment_count": 3,
        },
    )
    assert daily_resp.status_code == 201
    daily_id = daily_resp.json()["sip_id"]

    ex_daily = client.post(
        "/sips/execute-due",
        json={"as_of_date": "2026-12-05", "sip_id": daily_id},
    )
    assert ex_daily.status_code == 200
    assert ex_daily.json()["executed_count"] == 3
    assert [i["scheduled_date"] for i in ex_daily.json()["executed_instalments"]] == [
        "2026-12-01",
        "2026-12-02",
        "2026-12-03",
    ]
    assert client.get("/users/u1/sips").json()["sips"][0]["status"] == "completed"

    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    today_iso = datetime.now(timezone.utc).date().isoformat()
    weekly_resp = client.post(
        "/sips",
        headers={"Idempotency-Key": "weekly-yest"},
        json={
            "user_id": "u1",
            "amount_inr": "250.00",
            "frequency": "weekly",
            "start_date": yesterday,
        },
    )
    assert weekly_resp.status_code == 201
    weekly_body = weekly_resp.json()
    assert weekly_body["catchup_due"] is True
    assert "start_date_in_past_catchup_due" in weekly_body["warnings"]

    ex_weekly = client.post(
        "/sips/execute-due",
        json={"as_of_date": today_iso, "sip_id": weekly_body["sip_id"]},
    )
    assert ex_weekly.status_code == 200
    assert ex_weekly.json()["executed_count"] == 1
    assert ex_weekly.json()["executed_instalments"][0]["scheduled_date"] == yesterday


def test_sip_pause_resume_and_terminal_cancel_preserve_ledger_history(tmp_path):
    client, _ = _make_client(tmp_path)
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    sip_id = client.post(
        "/sips",
        headers={"Idempotency-Key": "life-create"},
        json={
            "user_id": "u1",
            "amount_inr": "500.00",
            "frequency": "daily",
            "start_date": "2026-12-10",
        },
    ).json()["sip_id"]

    client.post("/sips/execute-due", json={"as_of_date": "2026-12-10", "sip_id": sip_id})

    p1 = client.post(f"/sips/{sip_id}/pause", headers={"Idempotency-Key": "pause-1"})
    assert p1.status_code == 200
    assert p1.json()["status"] == "paused"

    p2 = client.post(f"/sips/{sip_id}/pause", headers={"Idempotency-Key": "pause-2"})
    assert p2.status_code == 200
    assert p2.json()["status"] == "paused"
    assert "already paused" in p2.json()["warning"].lower()

    ex_while_paused = client.post(
        "/sips/execute-due",
        json={"as_of_date": "2026-12-12", "sip_id": sip_id},
    )
    assert ex_while_paused.json()["executed_count"] == 0
    assert len(ex_while_paused.json()["skipped_sips"]) == 1

    res = client.post(
        f"/sips/{sip_id}/resume",
        headers={"Idempotency-Key": "resume-1"},
        json={"as_of_date": "2026-12-12"},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "active"
    assert res.json()["next_due_date"] == "2026-12-13"

    c1 = client.post(f"/sips/{sip_id}/cancel", headers={"Idempotency-Key": "cancel-1"})
    assert c1.status_code == 200
    assert c1.json()["status"] == "cancelled"

    res_after_cancel = client.post(
        f"/sips/{sip_id}/resume",
        headers={"Idempotency-Key": "resume-after-cancel"},
        json={"as_of_date": date(2026, 12, 13).isoformat()},
    )
    assert res_after_cancel.status_code == 409
    assert res_after_cancel.json()["code"] == "sip_cancelled"

    ledger = client.get("/users/u1/ledger").json()
    assert ledger["summary"]["entry_count"] == 1
    assert ledger["summary"]["total_invested_inr"] == "500.00"


def test_execute_due_fails_closed_when_price_provider_unavailable(tmp_path):
    client, db_path = _make_client(tmp_path, mode="failing")
    client.post("/users", json={"user_id": "u1", "display_name": "Manesh"})

    sip_id = client.post(
        "/sips",
        headers={"Idempotency-Key": "fail-sip-1"},
        json={
            "user_id": "u1",
            "amount_inr": "500.00",
            "frequency": "daily",
            "start_date": "2026-12-10",
        },
    ).json()["sip_id"]

    ex = client.post("/sips/execute-due", json={"as_of_date": "2026-12-10", "sip_id": sip_id})
    assert ex.status_code == 200
    body = ex.json()
    assert body["executed_count"] == 0
    assert len(body["failures"]) == 1
    assert body["failures"][0]["code"] == "price_unavailable"

    conn = connect_sqlite(db_path)
    assert conn.execute("SELECT COUNT(*) FROM sip_instalments").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0] == 0
    assert conn.execute("SELECT next_due_date FROM sips WHERE id = ?", (sip_id,)).fetchone()[0] == (
        "2026-12-10"
    )
    conn.close()
