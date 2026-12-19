# Changes

## v10
- **Local vs deployed**: `APP_ENV=local` (or opening the app on localhost / a Wi-Fi address) simulates plan payments with a test dialog; Razorpay is never contacted. `APP_ENV=production` (or any public domain) uses real Razorpay. See docs/LOCAL_DEVELOPMENT.md.
- **QR check-in link**: uses this computer's Wi-Fi address locally and `PUBLIC_URL` when deployed, so a stopped ngrok tunnel no longer breaks it. ngrok is not needed.
- **`.env` loading**: a pasted multi-line Google service-account JSON no longer causes "could not parse statement" errors; `scripts/fix_env.py` moves it to `secrets/google-service-account.json`. Start with `uvicorn app:app --reload --host 0.0.0.0` (no `--env-file`).
- **Setup help in the app**: step-by-step "how do I get this?" for Google Sheets ID, WhatsApp number, report e-mail (SMTP) and Exotel. Exotel accepts a dashed caller ID (`079-485-02630`) and a full flow URL.

## v9
- **Plans**: only Monthly and Yearly (one price each); new animated plan cards with the gym logo; "Request this plan" when online payment is off (no disabled button); no second cycle question; readable validation errors instead of `[object Object]`; manual activation uses the public Gym ID (e.g. `GYM-10003`). Existing plans convert automatically (old monthly price kept in the audit log).
- **Daily report**: on/off switch (saves immediately); goes to the owner's registered e-mail; `REPORT_TEST_EMAIL` no longer redirects reports; optional own-mailbox sender, else relay with Reply-To = owner.
- **WhatsApp / Exotel**: each gym sends only from its own number/account. The silent fallback to GymPilot's WhatsApp is removed (jobs are skipped and the owner alerted); the connected number is shown in the app. Exotel was already per gym and is covered by a test.
- **Project**: unused docs, 14 old migrations (squashed into baseline `20261221_01`) and build artefacts removed; step-wise architecture and use-case diagrams added.
- New migration `20261223_01` (WhatsApp display number, `gym_mail`).

---
## 1. Unlimited members, platform freeze, renewal banners
- Plans no longer have a member limit (price only). `sub_plans.member_limit` is kept and set to 0 = unlimited.
- A gym with no plan or an expired plan is frozen: every owner/staff API returns 402 `PLAN_EXPIRED` (only Billing and the small `/api/workspace` payload stay open), member QR check-in and the `/me` portal return 403, and the worker sends no WhatsApp/calls/reports/Drive sync. Data is never deleted. The last day of the plan is still active.
- Banner on every section for owner and staff every day from 6 days before the end (6,5,4,3,2,1 and the last day), red from 3 days. Staff see it without a pay button. Expired / no-plan shows a frozen state and locked navigation.
- In-app alert plus e-mail (if SMTP is set; `PLAN_EMAIL_REMINDERS=0` disables) once per day in the same window and once after expiry.
## 2. No free trial
- Registering creates no subscription. The owner lands on Billing and must buy a plan (or the project owner grants one from Plans > Activate manually).
- Existing trials are removed: Alembic `20261221_01` and an idempotent clean-up at every start delete `gym_subs` rows with no plan. Paid and admin-granted subscriptions are untouched.
## 3. Project-owner (MASTER) access to everything
- Gym detail: plan status/days left, GymPilot payments, users, and full unmasked members, payments and attendance (search, paging).
- New Users tab: all logins with gym, role, permissions, MFA, verified; user detail with recent activity.
- Backups per gym: Excel (all tables), JSON, and a members CSV in the owner Import format. Passwords and integration secrets are never included.
- MASTER only (not platform staff). Exports, lists and user views are written to the audit log.
## Tests
`tests/test_plan_enforcement.py` (new) plus updated payment/plan tests: 92 passing.
