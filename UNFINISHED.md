# Honest Unfinished & Pending Items

Items not yet executed or intentionally left for Manesh's manual submission steps:

1. **Local Windows Docker Desktop Run (`docker compose up --build`):**
   - `docker compose up --build -d` and end-to-end `scripts/verify.py` are now verified and passing on clean `ubuntu-latest` Linux via GitHub Actions CI (`docker-compose-verify`). On the local Windows machine, Docker Desktop (`//./pipe/dockerDesktopLinuxEngine`) remained stopped without elevation, so running the container locally still requires opening Docker Desktop once.
2. **Task 0 (Mobile App Profile, 3 Real Referrals/Feedback, Social Follows) & Task 1 (Kuber.AI Rs 10 Purchase Teardown):**
   - Kept strictly out of automated generation because real referrals, phone OTP/KYC, LinkedIn/Instagram/YouTube follows, and a real ₹10 UPI payment receipt cannot be simulated or fabricated. Templates remain ready in `docs/TASK0_ONE_PAGER_TEMPLATE.md` and `docs/TASK1_TEARDOWN_TEMPLATE.md`.
3. **Optional Live LLM Classifier Layer:**
   - Conversation intent classification currently runs on deterministic safety, pattern, Hinglish, Devanagari, and amount rules without external paid LLM calls (`offline-safe`, Rs 0 budget). An optional allowlisted LLM intent pre-classifier can be plugged ahead of `classify_and_plan_turn` if an API key is provided later, while keeping all pricing, confirmation, and money logic strictly rule-based.
4. **Personal Voice Review & Video Hosting Preference:**
   - A `2.71 min` narrated walkthrough MP4 covering the live React UI, API flows, tests, and CI is already generated and hosted on GitHub Release `v1.0.0`. Manesh may review/personalize `DECISIONS.md` in his own words and optionally mirror the MP4 to Unlisted YouTube/Loom before sending the submission email to `talent.acquisition@simplifymoney.in`.
