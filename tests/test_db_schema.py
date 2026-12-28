import sqlite3

import pytest

from app.infrastructure.db import connect_sqlite, init_db
from app.infrastructure.models import EXPECTED_TABLES


def test_init_db_creates_all_expected_tables_and_foreign_keys(tmp_path):
    db_file = tmp_path / "kuber_test.db"
    conn = connect_sqlite(str(db_file))
    init_db(conn)

    fk_row = conn.execute("PRAGMA foreign_keys;").fetchone()
    assert fk_row is not None and fk_row[0] == 1

    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%';"
    ).fetchall()
    table_names = {r[0] for r in rows}
    assert EXPECTED_TABLES.issubset(table_names)
    conn.close()


def test_idempotency_unique_constraint_prevents_duplicate_records(tmp_path):
    conn = connect_sqlite(str(tmp_path / "idem.db"))
    init_db(conn)
    conn.execute(
        "INSERT INTO users (id, display_name, created_at) "
        "VALUES ('u1', 'Manesh', '2026-12-28T00:00:00Z')"
    )
    insert_sql = """
        INSERT INTO idempotency_records (
            id, user_id, operation, idempotency_key, request_hash,
            response_status, response_body, resource_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    conn.execute(
        insert_sql,
        ("i1", "u1", "purchase", "key-1", "hash-a", 201, "{}", "p1", "2026-12-28T00:00:00Z"),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            insert_sql,
            ("i2", "u1", "purchase", "key-1", "hash-a", 201, "{}", "p2", "2026-12-28T00:00:01Z"),
        )
    conn.close()


def test_sip_instalment_unique_constraint_prevents_double_schedule(tmp_path):
    conn = connect_sqlite(str(tmp_path / "sip_uniq.db"))
    init_db(conn)
    conn.execute(
        "INSERT INTO users (id, display_name, created_at) "
        "VALUES ('u1', 'Manesh', '2026-12-28T00:00:00Z')"
    )
    conn.execute(
        """
        INSERT INTO sips (
            id, user_id, amount_paise, frequency, start_date, day_of_month,
            next_due_date, status, idempotency_key, request_hash, trace_id,
            created_at, updated_at
        ) VALUES (
            's1', 'u1', 50000, 'daily', '2026-12-28', NULL,
            '2026-12-28', 'active', 'k-s1', 'h1', 't1',
            '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z'
        )
        """
    )
    inst_sql = """
        INSERT INTO sip_instalments (
            id, sip_id, user_id, scheduled_date, executed_at, amount_paise,
            gold_quantity_grams, price_per_gram_inr, price_snapshot_id, status,
            idempotency_key, trace_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    conn.execute(
        inst_sql,
        (
            "inst1",
            "s1",
            "u1",
            "2026-12-28",
            "2026-12-28T01:00:00Z",
            50000,
            "0.0667",
            "7500.00",
            None,
            "executed",
            "sip:s1:2026-12-28",
            "t2",
        ),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            inst_sql,
            (
                "inst2",
                "s1",
                "u1",
                "2026-12-28",
                "2026-12-28T01:00:05Z",
                50000,
                "0.0667",
                "7500.00",
                None,
                "executed",
                "sip:s1:2026-12-28:retry",
                "t3",
            ),
        )
    conn.close()


def test_ledger_entries_are_append_only_at_db_layer(tmp_path):
    conn = connect_sqlite(str(tmp_path / "ledger_ro.db"))
    init_db(conn)
    conn.execute(
        "INSERT INTO users (id, display_name, created_at) "
        "VALUES ('u1', 'Manesh', '2026-12-28T00:00:00Z')"
    )
    conn.execute(
        """
        INSERT INTO ledger_entries (
            id, user_id, entry_type, source_id, amount_paise,
            gold_quantity_grams, price_per_gram_inr, status, trace_id, created_at
        ) VALUES (
            'l1', 'u1', 'purchase', 'p1', 50000,
            '0.0667', '7500.00', 'completed', 't1', '2026-12-28T00:00:00Z'
        )
        """
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE ledger_entries SET amount_paise = 100 WHERE id = 'l1'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM ledger_entries WHERE id = 'l1'")
    conn.close()
