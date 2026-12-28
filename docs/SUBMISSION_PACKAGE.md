# Final Submission Package & Email Draft

## Submission Target
- **To:** `talent.acquisition@simplifymoney.in`
- **Subject:** `Simplify Money | Software Engg Intern - AI | Manesh Sunil Jadhav`
- **Deadline:** `29 December 2026, ~2:03 PM IST`

---

## Verified Repository & Links
- **Public GitHub Repo:** https://github.com/maneshdev-cloud/simplify-money-kuber (incremental commits on `main`, zero secrets/`.env`/`.db` in history)
- **GitHub Actions CI (Passing):** https://github.com/maneshdev-cloud/simplify-money-kuber/actions (`frontend-build`, `test-and-lint` 90/90 + `ruff`, and `docker-compose-verify` live multi-stage container check)
- **README:** [README.md](../README.md)
- **Decision Log:** [DECISIONS.md](../DECISIONS.md) *(Personalize wording in your own voice before sending)*
- **AI & Error Disclosure:** [AI_DISCLOSURE.md](../AI_DISCLOSURE.md) *(Includes real defects caught during build)*
- **Unfinished List:** [UNFINISHED.md](../UNFINISHED.md)
- **Walkthrough Video Script (< 5 min):** [WALKTHROUGH_SCRIPT.md](WALKTHROUGH_SCRIPT.md)
- **Hosted Walkthrough Video (`2.71 min` MP4, Release `v1.0.0`):** https://github.com/maneshdev-cloud/simplify-money-kuber/releases/download/v1.0.0/simplify_money_kuber_walkthrough.mp4 *(Optionally re-upload this MP4 to Unlisted YouTube/Loom if you prefer a streaming link)*

---

## Required Email Attachments
1. `Task0_One_Pager_Manesh_Jadhav.pdf` (built from [TASK0_ONE_PAGER_TEMPLATE.md](TASK0_ONE_PAGER_TEMPLATE.md) with real phone screenshots & friend feedback)
2. `Task1_Kuber_Teardown_Manesh_Jadhav.pdf` (built from [TASK1_TEARDOWN_TEMPLATE.md](TASK1_TEARDOWN_TEMPLATE.md) with real ₹10 transaction proof, timestamp & exact nudges)
3. Updated CV PDF (`Manesh_Sunil_Jadhav_CV.pdf`)
*(Optional backup: `git archive` zip if you also want to attach source, though the public GitHub link has full commit history.)*

---

## Ready-to-Send Email Draft

**Subject:** `Simplify Money | Software Engg Intern - AI | Manesh Sunil Jadhav`

Hi Simplify Money Talent Acquisition Team,

Please find below my completed submission for the **Software Engineering Intern (Gen AI & Python)** assignment:

- **GitHub Repository (with real incremental commits):** https://github.com/maneshdev-cloud/simplify-money-kuber
- **Walkthrough Video (`2.71 min`):** https://github.com/maneshdev-cloud/simplify-money-kuber/releases/download/v1.0.0/simplify_money_kuber_walkthrough.mp4
- **GitHub Actions CI Status:** https://github.com/maneshdev-cloud/simplify-money-kuber/actions (Vite/React build, 90/90 automated tests, `ruff`, and clean Linux `docker compose up --build -d` + `scripts/verify.py` passing)
- **Attached PDFs:** Task 0 App & Referral One-Pager, Task 1 Kuber.AI ₹10 Digital Gold Teardown, and my updated CV.
- **Included Repository Docs:** `README.md`, `DECISIONS.md`, `AI_DISCLOSURE.md`, `UNFINISHED.md`, and `scripts/verify.py`.

### Approach
- Separated deterministic financial logic (`Decimal` paise integer storage, `ROUND_HALF_UP` to 4 decimal grams) strictly from conversational intent planning so free-form chat or LLM-style inputs can never bypass validation or move money directly.
- Treated idempotency and auditability as database invariants using canonical SHA-256 request hashes, unique constraints (`(user_id, operation, idempotency_key)` and `(sip_id, scheduled_date)`), `BEGIN IMMEDIATE` serialization, and SQLite triggers preventing `UPDATE`/`DELETE` on `ledger_entries`.
- Built category-level safety and intent handlers covering English + Hinglish queries, Gold vs FD balance, empathetic family-safety responses, two-step confirmation before purchases/SIPs, ambiguous multi-SIP pause disambiguation, and prompt-injection/amount-abuse blocks.
- Tied every HTTP hop, price lookup, database mutation, and error response to a single `trace_id` inside structured JSON logs while masking idempotency keys.

### Challenges & How They Were Solved
- **Monthly 31st SIP Date Drift:** Advancing directly from clamped dates causes `31 Jan -> 28 Feb -> 28 Mar` drift. Solved by persisting the original `day_of_month` anchor (`31`) separately and clamping per calendar month (`2026-02-28`, `2024-02-29` in leap years, returning cleanly to `2026-03-31`).
- **Hinglish Advice vs Buy Premature Classification:** Initial intent order matched buy verbs (`buy`, `kharidna`) inside `"kya abhi sona kharidna sahi hai? should buy sona now"`, triggering purchase confirmation instead of gold advice. Caught by unit tests and fixed by checking advice-question framing ahead of purchase execution intent.
- **IEEE-754 Float Truncation & Fail-Closed Pricing:** Rejected JSON floats before domain math (`19.99 * 100` truncates to `1998` paise via `int()`) and implemented `fixed_demo`, `fetched` (TTL cache fallback), and `failing` modes so price outages never produce partial ledger rows.
- **Log Pipe Blocking Under Windows Subprocess Tests:** Streaming chatty JSON stdout logs into an unread subprocess pipe deadlocked end-to-end verification tests until switched to file-backed child log capture (`tests/test_verify_script.py`).

### Solution, Deployment & Execution Details
- **Stack:** Python 3.12, FastAPI, Pydantic v2, SQLite (WAL + Foreign Keys + Append-Only Triggers), React + Vite + TypeScript frontend (`frontend/` with cumulative gold & GST/spread charts and SIP schedule preview), pytest, ruff, multi-stage Docker Compose, GitHub Actions CI.
- **Quick Start (`docker compose up --build` or `uvicorn`):**
  1. `git clone https://github.com/maneshdev-cloud/simplify-money-kuber.git && cd simplify-money-kuber`
  2. `docker compose up --build` (multi-stage Dockerfile builds `frontend/dist` and serves the full UI + API at `http://127.0.0.1:8000`)
  3. Run full end-to-end smoke check: `python scripts/verify.py --base-url http://127.0.0.1:8000`
  4. Run full automated suite: `pytest -v` (`90 passed`) & `ruff check app tests scripts` (`All checks passed!`)

Thank you for your time and review. Looking forward to discussing the engineering tradeoffs in the next round.

Best regards,
Manesh Sunil Jadhav

---

## Final Pre-Send Verification Checklist
- [x] Dedicated React + Vite + TypeScript frontend built, integrated into FastAPI & multi-stage Dockerfile, and verified at desktop (`1280×840`) + mobile (`390×844`) with zero console errors or overflow.
- [x] GitHub Actions CI (`frontend-build`, `test-and-lint`, `docker-compose-verify`) green on `main`.
- [x] Walkthrough video (`2.71 min` narrated MP4) rendered and uploaded to Release `v1.0.0` (verified HTTP `200`; optionally mirror to Unlisted YouTube/Loom before sending).
- [ ] Personalize wording inside `DECISIONS.md` if you want minor edits in your own voice.
- [ ] Complete `docs/TASK0_ONE_PAGER_TEMPLATE.md` with your 3 real friend referrals/feedback & cropped screenshots -> export PDF.
- [ ] Complete `docs/TASK1_TEARDOWN_TEMPLATE.md` with your real ₹10 Kuber.AI gold purchase screenshots, exact nudges, timestamp & 3 improvements -> export PDF.
- [ ] Attach `Task0_One_Pager_Manesh_Jadhav.pdf`, `Task1_Kuber_Teardown_Manesh_Jadhav.pdf`, and your CV PDF, verify recipient (`talent.acquisition@simplifymoney.in`) and exact subject line, and send before **29 Dec 2026, ~2:03 PM IST**.
