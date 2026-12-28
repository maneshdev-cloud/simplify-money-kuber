# Honest Unfinished & Pending Items

Items not yet executed or intentionally left for Manesh's manual submission steps:

1. **Docker Desktop Engine Verification (`docker compose up --build`):**
   - `Dockerfile` and `docker-compose.yml` are written and `docker compose config` validated cleanly, but the local Docker Desktop daemon (`//./pipe/dockerDesktopLinuxEngine`) was stopped during development, so an actual container image build and container healthcheck run still need to be executed once Docker Desktop is started.
2. **Task 0 (Mobile App Profile, 3 Real Referrals/Feedback, Social Follows) & Task 1 (Kuber.AI Rs 10 Purchase Teardown):**
   - Kept out of automated backend scope as agreed; Manesh is completing these on his phone directly with real screenshots and one-pager / teardown PDFs.
3. **Optional Live LLM Classifier Layer:**
   - Conversation intent classification currently runs on deterministic safety, pattern, Hinglish, and amount rules without external paid LLM calls (`offline-safe`, Rs 0 budget). An optional allowlisted LLM intent pre-classifier can be plugged ahead of `classify_and_plan_turn` if an API key is provided later, while keeping all pricing, confirmation, and money logic strictly rule-based.
4. **Personal Voice Review & Video Walkthrough:**
   - Manesh should personalize `DECISIONS.md` in his own words, record the <5-minute walkthrough showing live terminal + `verify.py` + `pytest` + `trace_id` log trace, and complete the submission email checklist to `talent.acquisition@simplifymoney.in`.
