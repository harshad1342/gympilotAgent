# GymPilot - End-to-End Setup

Gym management SaaS for Indian gyms: members, payments, QR attendance, automatic WhatsApp and call reminders, daily owner report.
Every gym sends from **its own** WhatsApp number, Exotel account and e-mail address.

Docs: [architecture](docs/architecture.md) · [use cases](docs/use-cases.md) · [daily report](docs/DAILY_REPORT.md) · [WhatsApp](docs/WHATSAPP_SETUP.md) · [Exotel](docs/EXOTEL_SETUP.md) · [Razorpay](docs/RAZORPAY_SETUP.md) · [Google Drive](docs/GOOGLE_DRIVE_SETUP.md) · [deployment](docs/DEPLOYMENT.md) · [troubleshooting](docs/ADMIN_AND_TROUBLESHOOTING.md)

Tests: `PYTHONPATH=. python -m pytest -q tests`. Migrations: `alembic upgrade head` (baseline `20261221_01`; databases older than v8 should be upgraded to v8 first, then `alembic stamp 20261221_01`).

## 1. Install (local)

1. Install Python 3.11+.
2. From the project folder, create and activate a virtual environment (Windows PowerShell):
   ```powershell
   py -3 -m venv gympilotvenv
   .\gympilotvenv\Scripts\Activate.ps1
   ```
3. Install dependencies:
   ```powershell
   python -m pip install -r requirements.txt
   ```
4. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
   The example uses SQLite, so no database account is required for local development.

## 2. Neon database
1. Sign up at neon.tech, create a project (region: Singapore or closest to India).
2. Copy the connection string (it ends with `?sslmode=require`).
3. Copy `.env.example` to `.env` and paste it as `DATABASE_URL`.
4. Set `APP_SECRET` (long random text), `MASTER_EMAIL`, `MASTER_PASSWORD` (your platform-owner login).
Tables are created automatically on first start (use Alembic for production).

## 3. Run
Generate a secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"`, then set the result as `APP_SECRET` in `.env`. Optionally configure `MASTER_EMAIL` and `MASTER_PASSWORD` there too. Start from the project directory:
```powershell
uvicorn app:app --reload --host 0.0.0.0
```
`--host 0.0.0.0` lets a phone on the same Wi-Fi open the QR check-in page. Do not add `--env-file`: GymPilot reads `.env` itself (and copes with a pasted multi-line Google key). Open <http://127.0.0.1:8000>. See [local development](docs/LOCAL_DEVELOPMENT.md).
The application is split into the `gympilot_core/` package for persistence (`database.py`), domain models (`models.py`), request schemas (`schemas.py`), audit recording (`audit.py`), and core API routes (`routes/core.py`). `app.py` holds shared services, authentication dependencies, app startup and router registration. `extras.py` contains subscription, platform, reporting, support and integration routes.
Open http://127.0.0.1:8000. The background worker runs inside the same process for local development (set `WORKER=0` to disable). The owner Earnings page now requires the owner password on every unlock; staff cannot view financial data. Daily, monthly and yearly collection summaries are included.

## 4. Test the full flow (mock mode, no credentials needed)
1. Register a gym, then add a member from **Members**. You can also import members from **More tools > Import**.
2. Open **QR**, print the gym check-in code and display it at the entrance. A member scans it, verifies their registered phone with an OTP, and explicitly approves the check-in. `OTP_MOCK=1` shows the development OTP; configure WhatsApp before using `OTP_MOCK=0`.
3. Background processing checks reminders automatically (once per minute by default). No manual agent run is required. With blank WhatsApp credentials, messages use the mock sender; calls are skipped until a gym links Exotel. Jobs respect consent, opt-outs, quiet hours and retry rules.
4. Open **More tools > Automations** to change the send window or pause automations. **More tools > Reports** contains Excel/PDF downloads and monthly PDFs.
5. Members can sign in at `/me` with their Gym ID and registered mobile to see their account and send private support requests to their gym.
6. Log in with `MASTER_EMAIL` to see the platform dashboard, date-filtered charts, Excel export, gym details, support queue, plans and the audit log.
7. Gym owners can edit gym details from **View profile**. Profile changes and important account actions are recorded in the platform audit log, visible only to the project owner.
Note: the worker is in-process; `WORKER=0` disables it. Run a single application instance unless background jobs are moved to a separate worker.

## 5. Go live with WhatsApp (Meta Cloud API)
1. developers.facebook.com > create Business app > add WhatsApp > add and verify the gym number.
2. Create a template named `gym_alert` (category Utility, or Marketing for "we miss you" messages) with body: `Hi {{1}}, message from {{2}}: {{3}}` (no newlines in variables).
3. Create a permanent System User token. Put the token in `WA_TOKEN`, the WhatsApp **Phone Number ID** in `WA_PHONE_ID`, and the approved template name in `WA_TEMPLATE` in `.env`, then restart.
4. A Meta developer account and WhatsApp Business setup are required. Do not use a made-up token or another business's credentials. Leave `WA_TOKEN` and `WA_PHONE_ID` empty for local mock-mode testing.

## 6. Go live with calls (Exotel)
Each gym connects its own Exotel account on the **Calling** page and pays Exotel directly. See [docs/EXOTEL_SETUP.md](docs/EXOTEL_SETUP.md).
The server needs only `ENC_KEY`, `EXOTEL_WEBHOOK_SECRET` and an HTTPS `PUBLIC_URL`.

## 7. Deploy
For a first live pilot, use Render/Railway or a managed VPS with managed PostgreSQL. Configure secrets in the host dashboard, use HTTPS, and store uploaded files in persistent object storage. Do not deploy a production database with `AUTO_CREATE=1`; run `alembic upgrade head` as a release step.

For a single-process pilot, use one app instance with `WORKER=1`. For production scaling, use a web service with `WORKER=0` and a separate worker service (`python worker.py`). Do not scale the web service while its in-process worker is enabled, or each replica may dispatch duplicate jobs. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) and [docs/GLOBAL_SAAS_READINESS.md](docs/GLOBAL_SAAS_READINESS.md) for the recommended topology, scaling, data isolation, privacy and global expansion plan.
Production DB: Neon paid, or Supabase / AWS RDS Mumbai.

## 8. Main workspace sections
- **Overview**: gym-owner key metrics and charts, filtered by a selectable date range. The sidebar displays the saved gym-owner name (or the owner login email until a name is saved).
- **Members**: add/manage members, payments, check-ins and member profiles; narrow the member list by join date, name, member ID/code, contact number, or plan/status.
- **QR**: print the check-in QR code. A member scans, enters their mobile, verifies an OTP, then explicitly approves attendance. Rotating revokes the previous QR.
- **Support**: private member-to-gym requests, plus separate GymPilot support tickets for platform, billing or integration issues. Filter ticket lists by creation date.
- **Billing**: gym subscription plans and payment status, with a date filter for billing history. The platform owner creates monthly/optional annual prices in Plans; gym owners pay through Razorpay links. A term applies only after the signed webhook confirms payment. Renewals are manual, not recurring. There is no free trial and every plan has unlimited members; a gym without an active plan is frozen (owner, staff and members) but its data is retained.
- **More tools > Import**: upload only `.csv` or `.xlsx` files. Preview and validate rows before confirming. Required columns: `name`, `phone`; optional: `plan`, `amount`, `join_date`, `expiry`. Imported members have no messaging consent until it is recorded.
- **More tools > Reports**: choose a start/end date and optionally filter by member name, ID/code, contact number, or subscription plan/status. The combined Excel export includes Members, Payments, Attendance, Automations and Events; individual Excel/PDF downloads use the same filters. Date ranges apply to each sheet's own event date. Monthly PDF summaries are listed here and generated automatically on the first of each month.
- **More tools > Automations**: configure automatic reminders and quiet hours; view job history within a date range. The background worker processes jobs automatically when enabled.
- **More tools > Alerts**: account notifications and failed sends, filterable by date.
- **More tools > Team**: staff permissions and branches.
- **View profile**: update gym contact/details; edits are written to the master-only audit log.
- **Platform owner**: Platform dashboard and date-range Excel export, Gyms (click through for account details), Support, Plans, and Audit log.
- **Attendance**: select a start/end date to review check-ins and daily totals, then export the same date range to Excel. It reuses the existing `attendance` table; one member can have at most one check-in per day.
- **Payment receipts**: cash remains the default. For UPI, record the payer's UPI ID, app, and transaction reference when adding or renewing a membership. Transaction references cannot be reused. Member payment history and Excel reports show these receipt details; cash rows have no UPI fields.
- **Platform staff**: the project owner can create Support, Operations, Billing, and Auditor accounts. Access is enforced by API permissions; the UI only displays sections allowed for the signed-in role. Only the project owner can create, list, or remove platform staff.
- **Audit log**: the project owner can filter by date, exact action, or text matching the actor, gym, action, or entity. It is a read-only filtered search, not an arbitrary SQL console.
- **Browser URLs and API URLs**: pages use readable paths such as `/members`, `/attendance`, and `/platform/audit`; their JSON endpoints remain under `/api/`, such as `/api/members` and `/api/admin/audit`. The browser address bar shows the page route, not the data endpoint.


- **Razorpay**: configure `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` on the backend. Point the Razorpay webhook to `/api/razorpay/webhook` and subscribe to `payment_link.paid` (and optionally `payment.captured`). Never put gateway credentials in frontend code.
- **Gym profile and audit**: owners can edit their gym name, contact, address, website and opening hours from View profile. Updates and other important changes are recorded in `audit_logs`; only the platform-owner account can view the Audit log.

## 10. Production schema changes
The app's automatic table creation is suitable for local development. For an existing production database, set `AUTO_CREATE=0`, review and apply the checked-in Alembic migrations with `alembic upgrade head`. They add UPI receipt columns and the transaction-reference uniqueness index to `payments`, the `platform_staff_perms` table, the tenant-scoped `integration_events` table, and Exotel dispatch timestamps/status on `jobs`. Attendance already uses the `attendance` table; no duplicate attendance table is needed. If your database predates other model changes (gym profiles, annual pricing, subscription payments, audit records, or member-support tickets/messages), generate and review migrations for those changes before deployment. The models are imported through `app.py` so Alembic can discover them.

Gym subscriptions are separate from member payments. There is no free trial: a newly registered gym is frozen until it buys a plan, and plans have unlimited members. When a plan ends the whole platform is frozen for that gym until it renews. The project owner publishes plan prices; monthly or yearly checkout is available only when Razorpay is configured. A paid term is activated only after a valid signed Razorpay webhook confirms payment, and renewals are manual rather than recurring. Do not manually mark a checkout paid based only on the browser redirect.

## 9. v6: retention agent, replies and the 9 PM owner report
See `docs/retention_and_daily_report.md` for the full guide. Summary:
- **Absent 7 days** (per-gym `inactive_days`): one WhatsApp "we miss you" plus one call asking why; a WhatsApp follow-up at 14 days. Stops on check-in or reply.
- **Expiry**: WhatsApp reminders 4, 3, 2 and 1 day before expiry. A call is made 1 day before expiry. Nothing is sent after expiry.
- **Replies**: `STOP` opts out; any other WhatsApp reply is logged, the owner is notified, and pending calls to that member are cancelled. Staff can log a call outcome ("why not coming?") on the member page.
- **9 PM report**: each gym owner receives an HTML + text e-mail (check-ins, collections, expiring, expired, absent, replies, agent activity, failures). Recipient = gym report e-mail setting, else the owner's login e-mail; Sent once per gym per day (`daily_reports` table), with retries. If an owner WhatsApp number is set in Automations, a short WhatsApp summary is sent too.
- **New env vars**: `EXPIRY_REMIND_DAYS`, `EXPIRY_CALL_DAYS`, `REPORT_HOUR`.
- **Database**: new columns/table are added automatically on start when `AUTO_CREATE=1`; with `AUTO_CREATE=0` run `alembic upgrade head` (revision `20261208_01`).
- **UI**: all four HTML pages redesigned (dark gym theme).

## Documentation
- [Deployment, scaling and backup](docs/DEPLOYMENT.md)
- [WhatsApp templates (Hindi, Gujarati, English)](docs/WHATSAPP_SETUP.md)
- [Multilingual calls (Exotel)](docs/EXOTEL_SETUP.md)
- [Google Drive setup](docs/GOOGLE_DRIVE_SETUP.md)
- [Architecture](docs/architecture.md) and [use cases](docs/use-cases.md)
- [Reminders and daily report](docs/retention_and_daily_report.md)
- [Business overview](docs/business-overview.md)

## Troubleshooting

**"Bad credentials" when logging in as the platform owner (`MASTER_EMAIL`).**
The platform owner account is created from `MASTER_EMAIL` / `MASTER_PASSWORD`. The app now reads `.env` itself, so `uvicorn app:app` works without `--env-file`. If you change `MASTER_PASSWORD` later, restart the server: the stored password is re-synced from the environment. The server logs `MASTER password synced from environment` when this happens. Enter the email exactly as set in `MASTER_EMAIL`, and check for a trailing space in `.env`.

## Gym profile photos (Google Drive)

Gym owners upload a photo on **Gym profile → Gym photo**. The file is saved to the owner's own Google Drive at `GymPilot/<Gym name>/image/`. Each upload creates a new file, so older photos remain in Drive. GymPilot stores the Drive link, the upload time and the uploader for every photo (table `gym_photos`). The platform owner sees the same history on **Gyms → (gym) → Profile photo uploads**. The owner must connect Google Drive first (Integrations). Accepted: PNG, JPEG or WebP, up to 5 MB.

Run `alembic upgrade head` on existing databases to create the `gym_photos` table (or let `AUTO_CREATE=1` do it).
