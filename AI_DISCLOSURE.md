# AI Usage & Concrete Error Disclosure

## Tools Used
- **Antigravity coding agent (Manesh's AI engineering assistant)** for:
  - Designing modular repository layout, SQLite schema, and incremental commit plan
  - Writing FastAPI endpoints, `Decimal` math helpers, SIP calendar rules, conversation planner, and `pytest` suites under strict Red -> Green TDD
  - Drafting initial documentation and verification automation

## What Was Checked Manually & Verified
- Verified separation from any prior assignment repository (`simplify-money-kuber` has its own `.git` history and clean `.venv`).
- Validated money rounding bounds (`500 / 7500 -> 0.0667`, `333.33 / 7500 -> 0.0444`), IEEE-754 float mismatch (`19.99 * 100`), idempotency `409 Conflict` vs replay, month-end `31 -> Feb 28/29 -> Mar 31`, prompt injection zero-ledger invariants, and end-to-end live `uvicorn` HTTP roundtrips (`scripts/verify.py`).
- Caught and resolved real defects introduced during AI generation before accepting commits (documented below).

---

## Real Defects Caught During This Build (With Before & After)

### 1. Hinglish Advice Misclassified as a Purchase Request (`app/domain/conversation.py`)
- **What went wrong:** In the first version of `classify_and_plan_turn`, `if is_buy_verb and _has_gold_term(lower):` executed before checking whether the user was asking an advice question (`"should"`, `"kya ... sahi hai"`, `?`). When `"kya abhi sona kharidna sahi hai? should buy sona now"` arrived, it saw `"buy"` + `"kharidna"` + `"sona"` and routed into `purchase_request` instead of `gold_advice`.
- **Before:**
  ```python
  if is_buy_verb and _has_gold_term(lower):
      return ConversationTurnPlan(intent="purchase_request", ...)
  if _has_gold_term(lower):
      return _build_gold_advice_plan(language)
  ```
- **After:** Added `is_advice_framing` detection (`should`, `kya abhi`, `sahi hai`, `worth buying`, `?` without concrete amount) **before** `purchase_request`:
  ```python
  is_advice_framing = bool(
      re.search(r"\b(?:should|sahi\s+hai|worth\s+buying|good\s+time|right\s+time|kya\s+abhi|is\s+it)\b", lower)
      or ("?" in lower and amount_inr is None)
  )
  if is_advice_framing and _has_gold_term(lower):
      return _build_gold_advice_plan(language)
  ```
- **Why dangerous/worse:** Asking whether gold is right right now should return balanced educational guidance, not push users into a purchase confirmation flow.
- **How caught:** `tests/test_conversation.py::test_gold_advice_and_hinglish_register_move_sensibly_toward_gold` failed (`assert 'purchase_request' == 'gold_advice'`).

### 2. SQLite Schema Edit Matched `messages` Instead of Only `ledger_entries` (`app/infrastructure/models.py`)
- **What went wrong:** While adding `UNIQUE (entry_type, source_id)` to `ledger_entries`, an automated text edit matched `trace_id TEXT NOT NULL, created_at TEXT NOT NULL);` in **two** tables, appending `UNIQUE (entry_type, source_id)` onto the `messages` table (which has no `entry_type` or `source_id` columns!).
- **Why dangerous/worse:** `init_db()` would have crashed immediately on every startup (`sqlite3.OperationalError: indexed columns are not unique / no such column: entry_type`).
- **How caught:** Tool output reported `Made 2 replacements` instead of 1; `app/infrastructure/models.py` was inspected immediately and the stray constraint was removed from `messages` before running tests.

### 3. Missing `'weekly'` & `'completed'` in Initial `sips` SQLite `CHECK` Constraint
- **What went wrong:** Stage 1 schema initially constrained `frequency IN ('daily', 'monthly')` and `status IN ('active', 'paused', 'cancelled')`, omitting `'weekly'` and `'completed'` needed for the `"weekly SIP starting yesterday"` and fixed-`instalment_count` Stage 2 requirements.
- **How caught:** Cross-checked Stage 1 `models.py` against the assignment brief API & scheduler rules before implementing Stage 2, adding `'weekly'`, `'completed'`, `end_date`, and `instalment_count` in Slice 5.

### 4. False IEEE-754 Example (`100.05`) in Initial Money Test (`tests/test_money.py`)
- **What went wrong:** First draft of `test_decimal_avoids_binary_float_arithmetic_error` assumed `int(100.05 * 100)` truncated to `10004`, whereas `100.05 * 100` rounds cleanly in 64-bit float (`10005`), failing the proof-of-float-bug assertion.
- **After:** Replaced with `19.99` (`int(19.99 * 100) == 1998` vs exact `Decimal("19.99") * 100 == 1999`), directly proving binary float truncation loss.
