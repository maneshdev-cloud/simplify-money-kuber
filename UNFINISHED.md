# Honest Unfinished & Pending Items

Items not yet executed or intentionally left for Manesh's manual submission steps:

1. **Local Windows Docker Desktop Run (`docker compose up --build`):**
   - `docker compose up --build -d` and end-to-end `scripts/verify.py` are now verified and passing on clean `ubuntu-latest` Linux via GitHub Actions CI (`docker-compose-verify`). On the local Windows machine, Docker Desktop (`//./pipe/dockerDesktopLinuxEngine`) remained stopped without elevation, so running the container locally still requires opening Docker Desktop once.
2. **Task 0 (Mobile App Profile, 3 Real Referrals/Feedback, Social Follows) & Task 1 (Kuber.AI Rs 10 Purchase Teardown):**
   - Kept out of automated backend scope as agreed; Manesh is completing these on his phone directly with real screenshots and one-pager / teardown PDFs.
3. **Optional Live LLM Classifier Layer:**
   - Conversation intent classification currently runs on deterministic safety, pattern, Hinglish, and amount rules without external paid LLM calls (`offline-safe`, Rs 0 budget). An optional allowlisted LLM intent pre-classifier can be plugged ahead of `classify_and_plan_turn` if an API key is provided later, while keeping all pricing, confirmation, and money logic strictly rule-based.
4. **Personal Voice Review & Video Walkthrough:**
   - Manesh should personalize `DECISIONS.md` in his own words, record the <5-minute walkthrough showing live terminal + `verify.py` + `pytest` + `trace_id` log trace, and complete the submission email checklist to `talent.acquisition@simplifymoney.in`.
