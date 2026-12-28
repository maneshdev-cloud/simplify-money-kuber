"""SQLite schema definition for Simplify Money Kuber.AI service."""

EXPECTED_TABLES: frozenset[str] = frozenset(
    {
        "users",
        "conversations",
        "messages",
        "price_snapshots",
        "purchases",
        "sips",
        "sip_instalments",
        "ledger_entries",
        "idempotency_records",
    }
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'active',
    state_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conversations_user_id
    ON conversations(user_id, created_at);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    intent TEXT,
    trace_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation_id
    ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS price_snapshots (
    id TEXT PRIMARY KEY,
    price_per_gram_inr TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    unit TEXT NOT NULL DEFAULT 'gram',
    source TEXT NOT NULL,
    provider_mode TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    is_fallback INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_price_snapshots_fetched_at
    ON price_snapshots(fetched_at DESC);

CREATE TABLE IF NOT EXISTS purchases (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    amount_inr TEXT NOT NULL,
    gold_quantity_grams TEXT NOT NULL,
    price_per_gram_inr TEXT NOT NULL,
    price_snapshot_id TEXT REFERENCES price_snapshots(id),
    price_source TEXT NOT NULL,
    price_timestamp TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'failed')),
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (user_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_purchases_user_created
    ON purchases(user_id, created_at);

CREATE TABLE IF NOT EXISTS sips (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    frequency TEXT NOT NULL CHECK (frequency IN ('daily', 'weekly', 'monthly')),
    start_date TEXT NOT NULL,
    day_of_month INTEGER,
    next_due_date TEXT NOT NULL,
    end_date TEXT,
    instalment_count INTEGER,
    status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'cancelled', 'completed')),
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_sips_due_status
    ON sips(status, next_due_date);

CREATE TABLE IF NOT EXISTS sip_instalments (
    id TEXT PRIMARY KEY,
    sip_id TEXT NOT NULL REFERENCES sips(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    scheduled_date TEXT NOT NULL,
    executed_at TEXT,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    gold_quantity_grams TEXT NOT NULL,
    price_per_gram_inr TEXT NOT NULL,
    price_snapshot_id TEXT REFERENCES price_snapshots(id),
    status TEXT NOT NULL CHECK (status IN ('scheduled', 'executed', 'skipped', 'failed')),
    idempotency_key TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    UNIQUE (sip_id, scheduled_date)
);

CREATE INDEX IF NOT EXISTS idx_sip_instalments_sip_date
    ON sip_instalments(sip_id, scheduled_date);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    entry_type TEXT NOT NULL CHECK (entry_type IN ('purchase', 'sip_instalment')),
    source_id TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    gold_quantity_grams TEXT NOT NULL,
    price_per_gram_inr TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'executed', 'failed')),
    trace_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (entry_type, source_id)
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_user_created
    ON ledger_entries(user_id, created_at, id);

CREATE TABLE IF NOT EXISTS idempotency_records (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_status INTEGER NOT NULL,
    response_body TEXT NOT NULL,
    resource_id TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    UNIQUE (user_id, operation, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_idempotency_lookup
    ON idempotency_records(user_id, operation, idempotency_key);

CREATE TRIGGER IF NOT EXISTS trg_ledger_entries_no_update
BEFORE UPDATE ON ledger_entries
BEGIN
    SELECT RAISE(ABORT, 'ledger_entries is append-only: UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_entries_no_delete
BEFORE DELETE ON ledger_entries
BEGIN
    SELECT RAISE(ABORT, 'ledger_entries is append-only: DELETE is forbidden');
END;
"""
