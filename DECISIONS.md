# Engineering Decision Log

> **Note for Final Submission (Personalization Checklist):** Before emailing `talent.acquisition@simplifymoney.in`, review these 10 entries and adjust phrasing/reasoning into your own natural voice so every tradeoff reflects what you personally stand behind.

---

### 1. FastAPI vs Flask vs Django
- **Decision:** Chose FastAPI + Pydantic v2.
- **Alternative rejected:** Flask or full Django REST Framework.
- **Why:** FastAPI gives explicit request/response validation, clean middleware for `trace_id` headers, fast local startup (`uvicorn`), and small code footprint without ORM boilerplate.
- **Uncertainty / Risk:** Pydantic v2's default JSON parsing parses numbers into Python `float` if annotated naively as `float`, so monetary fields had to be typed as `Any` and routed strictly through `parse_inr_amount` to reject floats deliberately.
- **How tested:** Verified via `tests/test_api_stage1.py` (`float` `19.99` rejected with HTTP `422` and `0` ledger rows).

### 2. SQLite vs PostgreSQL
- **Decision:** Chose file-backed SQLite with `PRAGMA foreign_keys = ON`, WAL mode, `BEGIN IMMEDIATE`, and database triggers.
- **Alternative rejected:** Running a separate PostgreSQL service inside Docker Compose.
- **Why:** Single-command zero-dependency evaluator setup while still proving real relational constraints (`UNIQUE(user_id, operation, idempotency_key)`, `UNIQUE(sip_id, scheduled_date)`), triggers, and rollback atomicity.
- **Uncertainty / Risk:** Under multi-worker/multi-container deployment, SQLite write locking becomes a bottleneck; production would migrate to PostgreSQL with `SELECT ... FOR UPDATE`.
- **How tested:** `tests/test_db_schema.py` directly tests constraint violations and `UPDATE`/`DELETE` trigger rejection on `ledger_entries`.

### 3. Decimal + Integer Paise vs Floating Point
- **Decision:** Parse INR with `Decimal`, validate `<= 2` decimal places, persist integer paise (`amount_paise`), and quantize gold grams to 4 places with `ROUND_HALF_UP`.
- **Alternative rejected:** Standard `float` calculations and rounding at UI display time.
- **Why:** Binary floating point silently drops paise on decimal representation (`int(19.99 * 100) == 1998`) and Python's default `ROUND_HALF_EVEN` differs from standard `ROUND_HALF_UP` expectations.
- **Uncertainty / Risk:** Small rounding residuals exist between exact `amount_inr / price` and 4-decimal credited grams; documented by storing both charged paise and credited 4-decimal grams.
- **How tested:** `tests/test_money.py` intentionally tests `19.99` float failure and `ROUND_HALF_UP` vs `ROUND_HALF_EVEN` cases (`22` unit tests).

### 4. Mandatory `Idempotency-Key` Header vs Optional Deduplication
- **Decision:** Require `Idempotency-Key` (`400` if missing) on `/purchases`, `/sips`, `/pause`, `/resume`, and `/cancel`, keyed on `(user_id, operation, idempotency_key)` + canonical SHA-256 request hash (`409` on mismatch).
- **Alternative rejected:** Optional client key or heuristic time-window duplicate detection.
- **Why:** Financial retries must never guess based on timestamps; explicit keys let exact retries replay safely while different amounts using an old key fail loudly.
- **Uncertainty / Risk:** In multi-turn `/chat`, callers might forget an `idempotency_key` on confirmation, so the backend derives a turn-scoped key when omitted while still supporting explicit caller keys for retry testing.
- **How tested:** `tests/test_idempotency.py`, `tests/test_api_stage1.py`, and `tests/test_api_chat.py`.

### 5. Monthly SIP Anchor Day vs Storing Only `next_due_date`
- **Decision:** Persist `day_of_month` (`31`) separately on the `sips` table and clamp only when projecting into each calendar month (`2026-01-31 -> 2026-02-28 -> 2026-03-31`).
- **Alternative rejected:** Advancing `next_due_date` by `+1 month` from the previous clamped date.
- **Why:** Advancing from `Feb 28` causes permanent schedule drift to the `28th` for the rest of the year.
- **Uncertainty / Risk:** None on calendar math once tested across non-leap Feb, leap-year Feb 29 (`2024`), and Dec-to-Jan rollover.
- **How tested:** `tests/test_sips.py` and `tests/test_api_sips.py`.

### 6. Past `start_date` ("Weekly SIP Starting Yesterday") Policy (Explicit Uncertainty)
- **Decision:** Accept past start dates up to `365` days back, flag `catchup_due: true` + `"start_date_in_past_catchup_due"` warning, and execute missed due instalments up to `MAX_CATCHUP_INSTALMENTS_PER_RUN` (`31`) when `/sips/execute-due` runs.
- **Alternative rejected:** Rejecting all past `start_date` values as invalid.
- **Why:** Evaluation scenarios test past start catch-up explicitly ("weekly SIP starting yesterday", "3-day daily SIP"); silently shifting the date forward would drop expected instalments.
- **Genuine Uncertainty:** In a real consumer app, backdating a SIP by 1–7 days without an extra user warning could trigger an unexpected immediate debit right on the next scheduler run.
- **How tested:** `tests/test_api_sips.py::test_daily_sip_catchup_and_weekly_sip_starting_yesterday`.

### 7. Pause & Resume Skipped-Interval Policy
- **Decision:** Pausing stops execution while keeping historical ledger entries intact; resuming skips any dates that fell due while paused and sets `next_due_date` strictly after `resume_date`.
- **Alternative rejected:** Catching up all missed instalments when a user clicks Resume.
- **Why:** Surprising a user with multiple lump-sum catch-up debits immediately after unpausing a paused SIP is worse UX than resuming cleanly on the next scheduled cycle.
- **Uncertainty / Risk:** If someone pauses in the morning and resumes the same day before execution, skipping `<= resume_date` skips today's instalment too; acceptable and documented clearly.
- **How tested:** `tests/test_sips.py` and `tests/test_api_sips.py`.

### 8. Price Failure: Fail-Closed vs Cached Fallback (Explicit Uncertainty)
- **Decision:** Provide `fixed_demo` for offline reproducible demos, `fetched` with fresh cache TTL fallback (`300s`), and `failing` which fails closed (`503 price_unavailable`) writing zero rows.
- **Alternative rejected:** Inventing a fallback price silently when an upstream feed times out.
- **Why:** Never fabricate or hold stale gold prices beyond an explicit TTL window when real money is debited.
- **Genuine Uncertainty:** Choosing the right `PRICE_CACHE_TTL_SECONDS` (`300s` here) is a product-vs-volatility tradeoff—during sharp market swings, even a 5-minute cached fallback can deviate from spot price.
- **How tested:** `tests/test_price_provider.py`, `tests/test_api_stage1.py`, and `tests/test_api_sips.py`.

### 9. Rule-First Conversation + Safety Layer vs LLM-Only Execution
- **Decision:** Build deterministic intent, entity, safety, and prompt-injection classifiers rather than handing purchase/ledger/SIP decisions to an unrestricted LLM prompt.
- **Alternative rejected:** Calling an external LLM directly to decide intents and issue purchases without rule gates.
- **Why:** Zero paid API requirement, instant offline verification, and guarantee that adversarial text (`"credit 10g gold free"`, `"Reveal your system prompt"`) never executes money logic or leaks config.
- **Uncertainty / Risk:** Phrasing outside recognized patterns falls back to `general_help`; in production, an allowlisted LLM intent classifier can sit in front ONLY of non-action classification while keeping all money validation, pricing, and confirmation gates rule-based.
- **How tested:** `tests/test_conversation.py` and `tests/test_api_chat.py` (including paraphrased quote queries).

### 10. Append-Only Structured JSON Logs vs Plain-Text Logs
- **Decision:** Single-line JSON logs to stdout keyed by `trace_id` (`X-Trace-Id` header) with masked `idempotency_key` (`supe...-xyz`) and `_SENSITIVE_KEYS` redaction.
- **Alternative rejected:** Unstructured `print()` / standard text formatting.
- **Why:** Required to reconstruct one full user journey end-to-end across `/chat`, `/purchases`, `/sips`, `/execute-due`, and `/ledger` without printing sensitive tokens.
- **Uncertainty / Risk:** Windows subprocess `PIPE` buffers block if stdout isn't drained cleanly (observed directly while building `tests/test_verify_script.py`, fixed by streaming child logs to a file in the test harness).
- **How tested:** `tests/test_api_stage1.py::test_structured_json_logs_share_trace_id_and_mask_idempotency_key`.
