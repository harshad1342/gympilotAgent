# GymPilot - End-to-End Setup

## 1. Install (local)
For the full Windows setup, webhook test commands, no-Meta mock workflow, and production checklist, see [the End-to-End Run Guide](docs/GymPilot_End_to_End_Run_Guide.docx) or its editable [Markdown source](docs/end_to_end_run_guide.md).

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
uvicorn --env-file .env app:app --reload
```
The application is split into the `gympilot_core/` package for persistence (`database.py`), domain models (`models.py`), request schemas (`schemas.py`), audit recording (`audit.py`), and core API routes (`routes/core.py`). `app.py` holds shared services, authentication dependencies, app startup and router registration. `extras.py` contains subscription, platform, reporting, support and integration routes.
Open http://127.0.0.1:8000. The background worker runs inside the same process (set `WORKER=0` to disable).

## 4. Test the full flow (mock mode, no credentials needed)
1. Register a gym, then add a member from **Members**. You can also import members from **More tools > Import**.
2. Open **QR**, print the gym check-in code and display it at the entrance. A member scans it, verifies their registered phone with an OTP, and explicitly approves the check-in. `OTP_MOCK=1` shows the development OTP; configure WhatsApp before using `OTP_MOCK=0`.
3. Background processing checks reminders automatically (once per minute by default). No manual agent run is required. With blank provider credentials, eligible jobs use the mock sender. Jobs respect consent, opt-outs, quiet hours and retry rules.
4. Open **More tools > Automations** to change the send window or pause automations. **More tools > Reports** contains Excel/PDF downloads and monthly PDFs.
5. Members can sign in at `/me` with their Gym ID and registered mobile to see their account and send private support requests to their gym.
6. Log in with `MASTER_EMAIL` to see the platform dashboard, date-filtered charts, Excel export, gym details, support queue, plans and the audit log.
7. Gym owners can edit gym details from **View profile**. Profile changes and important account actions are recorded in the platform audit log, visible only to the project owner.
Note: the worker is in-process; `WORKER=0` disables it. Run a single application instance unless background jobs are moved to a separate worker.

## 4a. Frontend, backend and n8n connection
The browser pages are served by FastAPI from `static/` and call same-origin `/api/...` endpoints. They do not call n8n directly, so the n8n secret and provider credentials stay on the backend. The owner dashboard uses `/api/dashboard`, `/api/members`, `/api/jobs`, and the other authenticated API routes. The platform-owner dashboard requires the `MASTER_EMAIL` / `MASTER_PASSWORD` account.

To connect the imported `gympilot-n8n.json` workflow:
1. Import it into your n8n instance and configure the workflow credentials and placeholders described in section 10. Activate the workflow; use the **Production** webhook URLs, not test URLs.
2. Set `N8N_WEBHOOK_URL` to the production `gympilot-job` webhook, `N8N_EVENT_URL` to the production `gympilot-event` webhook, and `N8N_SECRET` to the same long random value used by both n8n Header Auth credentials. Configure them as backend environment variables (or in `.env` for local development), then restart GymPilot.
3. Set `PUBLIC_URL` to the publicly reachable GymPilot backend origin. n8n calls back to `POST /api/n8n/callback`; the callback reports the job ID and success/failure. A locally running backend needs a secure tunnel for n8n Cloud to reach it.
4. The backend checks member consent, quiet hours, opt-outs, deduplication and retries. GymPilot sends call jobs directly to Exotel; eligible WhatsApp jobs may be sent by n8n. Business events are posted asynchronously to the event webhook.
5. Exotel posts call status to GymPilot's public HTTPS `/api/webhooks/call` endpoint. Keep provider and n8n secrets out of the frontend and source control.

The owner dashboard includes revenue, attendance and membership-status charts. Gym owners can create support tickets and continue the conversation in **Support**; the platform owner can set priority/status and reply from **Support**. With `AUTO_CREATE=1`, new tables are created at startup. For production with `AUTO_CREATE=0`, review and apply the checked-in Alembic migrations with `alembic upgrade head`.

The project-owner dashboard includes date-range charts and **Export Excel** (gyms, members, payments, attendance, automation jobs, n8n events, and both support-ticket types). Selecting a gym opens its profile, subscription, integration and usage details. Gym owners and staff with member-view permission can open a member from the Members table to see that member's payments, attendance and gym-support requests.

The **Support** workspace separates private member-to-gym tickets from GymPilot platform support. Members create and reply to their own tickets at `/me`; only their gym's owner/team can see and respond to them. GymPilot support tickets remain visible to the gym and project owner only.

## 5. Go live with WhatsApp (Meta Cloud API)
1. developers.facebook.com > create Business app > add WhatsApp > add and verify the gym number.
2. Create a template named `gym_alert` (category Utility, or Marketing for "we miss you" messages) with body: `Hi {{1}}, message from {{2}}: {{3}}` (no newlines in variables).
3. Create a permanent System User token. Put the token in `WA_TOKEN`, the WhatsApp **Phone Number ID** in `WA_PHONE_ID`, and the approved template name in `WA_TEMPLATE` in `.env`, then restart.
4. A Meta developer account and WhatsApp Business setup are required. Do not use a made-up token or another business's credentials. Leave `WA_TOKEN` and `WA_PHONE_ID` empty for local mock-mode testing.

## 6. Go live with calls (Exotel)
1. Create an Exotel account, complete KYC and get a caller ID (ExoPhone).
2. Build a Voice flow (applet) that plays your message, and copy its URL.
3. Configure the variables below and restart GymPilot. It initiates eligible calls directly; n8n is not in the Exotel call path.
4. Set `PUBLIC_URL` to the GymPilot origin reachable over public HTTPS, and set a random `EXOTEL_WEBHOOK_SECRET`. Exotel must reach `https://<your-domain>/api/webhooks/call`; localhost is not reachable by Exotel.
5. Only call members who gave consent; respect DND and TRAI rules.
These are account-specific credentials; they are not public/free values. Leave them blank to exercise the app's mock path.

### Provider environment variables

| Variable | Where to obtain it |
| --- | --- |
| `WA_TOKEN` | Meta Business/Developer dashboard: a system-user access token authorized for your WhatsApp Business account. Keep it private. |
| `WA_PHONE_ID` | Meta WhatsApp > API Setup: the **Phone Number ID** for the sending number (not the displayed phone number). |
| `WA_TEMPLATE` | The approved WhatsApp message-template name. `gym_alert` is the project's expected default, but you must create/approve it in Meta first. |
| `EXOTEL_SID` | Exotel account identifier (Account SID). |
| `EXOTEL_KEY`, `EXOTEL_TOKEN` | Exotel API key and API token from your Exotel account. |
| `EXOTEL_CALLER_ID` | Your verified ExoPhone/caller ID. |
| `EXOTEL_FLOW_URL` | URL of the Exotel call flow that handles the outbound call. |
| `EXOTEL_WEBHOOK_SECRET` | Private random secret used to sign per-call callback tokens. GymPilot passes a job-scoped HMAC token in the callback URL and verifies it with the stored call SID. |
| `N8N_WEBHOOK_URL` | Optional production n8n `gympilot-job` webhook. Used for eligible WhatsApp jobs only; never used to dispatch calls. |
| `N8N_EVENT_URL` | Optional production `gympilot-event` webhook for GymPilot business events. |
| `N8N_SECRET` | Shared secret for GymPilot-to-n8n requests and n8n callbacks/events. |
| `OTP_MOCK` | No provider value needed: keep `1` for local testing; set `0` only after configuring WhatsApp delivery. |
| `GOOGLE_SA_JSON` | The complete private-key JSON (one-line JSON text) or the path to its file for a Google Cloud service account with Sheets API access. Share the target spreadsheet with its `client_email`. |
| `RAZORPAY_WEBHOOK_SECRET` | The webhook secret you choose when creating the Razorpay webhook; it is not the Razorpay API secret. |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | Razorpay API credentials for creating server-side payment links. Store only in backend environment secrets. |
| `PUBLIC_URL` | Public origin of the deployed app, used in the gym join link, printed QR destination, reset links, and provider callbacks. |

Only `WA_TEMPLATE=gym_alert` and `OTP_MOCK=1` are safe ready-to-use development values. The other integration values are issued/configured for your own accounts; there are no shared or fabricated credentials that will work. Keep secrets in `.env` or your hosting provider's secret settings, never in source control.

## 7. Deploy
Use a host that keeps processes running (Render/Railway/VPS), not serverless.
Start command: `uvicorn app:app --host 0.0.0.0 --port $PORT`. Add all `.env` values as environment variables. Run ONE instance (the worker lives in-process).
Production DB: Neon paid, or Supabase / AWS RDS Mumbai.

## 8. Main workspace sections
- **Overview**: gym-owner key metrics and charts, filtered by a selectable date range. The sidebar displays the saved gym-owner name (or the owner login email until a name is saved).
- **Members**: add/manage members, payments, check-ins and member profiles; narrow the member list by join date, name, member ID/code, contact number, or plan/status.
- **QR**: print the check-in QR code. A member scans, enters their mobile, verifies an OTP, then explicitly approves attendance. Approved check-ins sync to Google Sheets when configured. Rotating revokes the previous QR.
- **Support**: private member-to-gym requests, plus separate GymPilot support tickets for platform, billing or integration issues. Filter ticket lists by creation date.
- **Billing**: gym subscription plans and payment status, with a date filter for billing history. The platform owner creates monthly/optional annual prices in Plans; gym owners pay through Razorpay links. A term applies only after the signed webhook confirms payment. Renewals are manual, not recurring. New gyms have a 14-day trial (50 members); expired gyms cannot add members, but their data is retained.
- **More tools > Import**: upload only `.csv` or `.xlsx` files. Preview and validate rows before confirming. Required columns: `name`, `phone`; optional: `plan`, `amount`, `join_date`, `expiry`. Imported members have no messaging consent until it is recorded.
- **More tools > Reports**: choose a start/end date and optionally filter by member name, ID/code, contact number, or subscription plan/status. The combined Excel export includes Members, Payments, Attendance, Automations and Events; individual Excel/PDF downloads use the same filters. Date ranges apply to each sheet's own event date. Monthly PDF summaries are listed here and generated automatically on the first of each month.
- **More tools > Integrations**: optional Google Sheets mirror and WhatsApp sender configuration. Sheets are not a separate primary navigation section and are not the source of truth; the page explains both connections and when they are needed.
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

The older `/join/{gym_id}` enquiry endpoint and related API routes are retained for compatibility, but the Requests page and public join link are no longer part of the owner navigation.

- **Google Sheets setup (optional legacy mirror)**: create a Google Cloud service account, enable Sheets API, put its JSON in `GOOGLE_SA_JSON`. Share the target spreadsheet with the service-account email, then save its Sheet ID in **More tools > Integrations**. Members, payments and attendance sync periodically, and approved attendance is queued for sync. This is optional and separate from the n8n event log; GymPilot remains the source of truth. The JSON contains private keys: do not commit it or share it.
- **Razorpay**: configure `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` on the backend. Point the Razorpay webhook to `/api/razorpay/webhook` and subscribe to `payment_link.paid` (and optionally `payment.captured`). Never put gateway credentials in frontend code.
- **Gym profile and audit**: owners can edit their gym name, contact, address, website and opening hours from View profile. Updates and other important changes are recorded in `audit_logs`; only the platform-owner account can view the Audit log.

## 9. Added in v3
Welcome WhatsApp on new/approved members, payment receipt WhatsApp, win-back reminder 3 days AFTER expiry (plus 7/3/1/0 before), login rate limit, n8n failure alert email (event JOB_FAILED), `smoke_test.py`, `Procfile`.

## 12. Production schema changes
The app's automatic table creation is suitable for local development. For an existing production database, set `AUTO_CREATE=0`, review and apply the checked-in Alembic migrations with `alembic upgrade head`. They add UPI receipt columns and the transaction-reference uniqueness index to `payments`, the `platform_staff_perms` table, the tenant-scoped `integration_events` table, and Exotel dispatch timestamps/status on `jobs`. Attendance already uses the `attendance` table; no duplicate attendance table is needed. If your database predates other model changes (gym profiles, annual pricing, subscription payments, audit records, or member-support tickets/messages), generate and review migrations for those changes before deployment. The models are imported through `app.py` so Alembic can discover them.

Gym subscriptions are separate from member payments. New gyms begin with a 14-day trial and a 50-member limit. The project owner publishes plan prices; monthly or yearly checkout is available only when Razorpay is configured. A paid term is activated only after a valid signed Razorpay webhook confirms payment, and renewals are manual rather than recurring. Do not manually mark a checkout paid based only on the browser redirect.

## 10. n8n automation (no-code sending, event capture, reports; also fill PASTE_ALERT_EMAIL)
Split of work: GymPilot owns call eligibility, direct Exotel call dispatch, Call SIDs, callbacks, retries, and job state. n8n handles eligible WhatsApp delivery, scheduled/email reports, event notifications, and optional non-critical automation.
Flow: an eligible WhatsApp job -> POST to n8n `gympilot-job` -> n8n sends WhatsApp -> n8n POSTs result to `/api/n8n/callback`. **Call jobs never go to n8n:** GymPilot initiates Exotel calls directly, stores the returned Call SID and dispatch timestamp, and Exotel posts terminal status to `/api/webhooks/call`.
Also: events (member added, payment, check-in, failed job) -> n8n `gympilot-event` -> `POST /api/n8n/event` -> stored in GymPilot with its gym and optional member ID. Owner exports contain only that gym's **Events** and **Automations** rows; the project owner export contains all gyms. Workbooks are generated from the database when downloaded, so no shared writable spreadsheet or Google credential is needed. Every night at 9 PM n8n pulls `/api/n8n/report` and emails each gym owner.
Steps:
1. Run n8n (n8n Cloud, or self-host; set timezone Asia/Kolkata). Import `gympilot-n8n.json`.
2. Create credentials: Header Auth `X-GymPilot-Secret` for both webhook nodes; Header Auth `Authorization: Bearer <WA token>` for Send WhatsApp; SMTP credentials. Exotel credentials are configured only in GymPilot's server environment.
3. Replace placeholders: `PASTE_PHONE_NUMBER_ID`, `PASTE_PUBLIC_URL` (report, n8n callback, and event callback nodes), `PASTE_SECRET` (n8n webhook/callback headers), `PASTE_FROM_EMAIL`, and `PASTE_ALERT_EMAIL`. The workflow no longer contains an Exotel call node.
4. Activate the workflow. Copy the Production URLs.
5. Website env: N8N_WEBHOOK_URL=<n8n>/webhook/gympilot-job, N8N_EVENT_URL=<n8n>/webhook/gympilot-event, N8N_SECRET=<same secret>, PUBLIC_URL=<your deployed site URL, reachable from n8n>. Restart. (Local testing: expose the site with ngrok.)
6. Test: add a member with a backdated join date and consents. Eligible WhatsApp jobs show DISPATCHED, then SENT after n8n calls back. GymPilot submits call jobs directly to Exotel; their status is updated by Exotel's `/api/webhooks/call` callback.
Notes: unset `N8N_WEBHOOK_URL` to send WhatsApp directly from GymPilot. Gyms with their own Meta credentials always send directly, so their tokens never enter n8n logs. IVR "press 3" can call `POST /api/n8n/optout` (body public_id, phone, same secret header). WhatsApp jobs stuck in DISPATCHED require checking n8n Executions. There is no manual "Run agent now" action.

## Documentation
See [docs/README.md](docs/README.md) for the runbook, architecture and use-case diagrams, and business overview.

## 13. Added in v4
- **Staff**: **More tools > Team**. Permissions: view, add members, payments, check-in. Everything else is denied by default for staff.
- **Branches**: managed in **More tools > Team**; assign members by member ID.
- **Alerts**: **More tools > Alerts** for failed sends and other account notifications.
- **Password reset**: "Forgot password" on login. Set SMTP_* to email the link (DEV_RESET=1 shows the token for testing).
- **Member portal**: `/me`: gym ID + mobile + OTP, then own plan, payments, visits.
- **Delivery webhooks**: Meta: callback `<site>/api/webhooks/whatsapp`, verify token = WA_VERIFY_TOKEN, app secret = WA_APP_SECRET, subscribe to `messages`. Exotel: GymPilot adds a signed `StatusCallback` to each direct call; Exotel posts terminal status to `<PUBLIC_URL>/api/webhooks/call`. Busy/no-answer/failed calls retry at most twice; unknown dispatch outcomes require manual review to avoid duplicate calls.
- **Alembic** (production): set AUTO_CREATE=0, run `alembic revision --autogenerate -m init` once, review it, then `alembic upgrade head`.
- Delivered/read status shows next to SENT in **More tools > Automations**.

## 14. Added in v5
- **MFA**: **More tools > Security**, any role. Scan/enter the key in Google Authenticator or Authy, confirm a code. Login then asks for the code. Recommended for your master account.
- **Email verification**: a link is emailed on registration (needs SMTP_*; with DEV_RESET=1 the token prints in the server log). Set REQUIRE_EMAIL_VERIFY=1 to pause messages/calls for gyms whose owner has not verified. Older accounts count as verified.
- **AI assistant**: the backend endpoint remains available for integrations; it is not a primary navigation section.
- **Monthly report**: the worker creates last month's PDF on the 1st (once per gym per month, enforced by a unique constraint), stores it, adds an Alert and emails it if SMTP is set. Find and download reports in **More tools > Reports**.
- **Per-gym WhatsApp number**: configure it in **More tools > Integrations** with its Phone Number ID, permanent token and template name. The token is encrypted at rest (set ENC_KEY to a Fernet key: `python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`). Credentials are validated with Meta on save (WA_SKIP_CHECK=1 to skip in dev). Gyms with their own number are sent directly by the website, not through n8n. Delivery webhooks only arrive if that number belongs to the same Meta app as WA_APP_SECRET.

## 11. Full stepwise run (copy-paste order)
1. Install Python and dependencies using sections 1–2. On Windows, activate `gympilotvenv` and copy `.env.example` to `.env`.
2. Set a unique `APP_SECRET`, `MASTER_EMAIL`, and strong `MASTER_PASSWORD`. For local testing, keep SQLite and leave WhatsApp, Exotel and n8n credentials empty (mock mode).
3. Start GymPilot from the project folder: `uvicorn --env-file .env app:app --reload`.
4. In a second terminal with the virtual environment active, run `python -m unittest discover -s tests -v`, then `python smoke_test.py`. Keep Exotel credentials unset and set `WORKER=0` when running tests to ensure no real calls are initiated.
5. Open http://127.0.0.1:8000. Log in with the master account for platform controls, or register a gym for the owner workspace. Print the QR, perform a member check-in, and open **More tools > Reports** and **Support** to explore the main flows.
6. To use Neon, configure `DATABASE_URL` as described in section 2. For production schema changes, set `AUTO_CREATE=0`, review and apply an Alembic migration.
7. Add n8n (section 10), then WhatsApp (section 5), then Exotel (section 6), one at a time. The worker dispatches eligible jobs automatically after each integration is configured.
8. Deploy (section 7): `Procfile` is included for Render/Railway. Run one instance only while the worker is in-process.
