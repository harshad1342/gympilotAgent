# GymPilot end-to-end runbook

## 1. Prerequisites

- Windows PowerShell
- Python 3.11 or newer
- Git (optional, for source updates)
- A PostgreSQL database for production; SQLite is adequate for local development
- n8n for optional WhatsApp/report/email workflows; Meta credentials for real WhatsApp delivery; Exotel credentials for real calls

Run every command below from the repository root, `E:\gympilot\gympilot`. Do not run Alembic from the virtual environment's `Scripts` directory.

## 2. Install and configure

```powershell
py -3 -m venv gympilotvenv
.\gympilotvenv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set at least:

- `APP_SECRET`: a private random value (generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`).
- `MASTER_EMAIL` and `MASTER_PASSWORD`: the platform-owner account.
- `DATABASE_URL`: leave the SQLite example for local development or use the PostgreSQL connection string for deployment.
- `AUTO_CREATE=1` for local development. Use `AUTO_CREATE=0` when production schema is managed with Alembic.

Keep `.env` and provider credentials out of source control.

## 3. Prepare the database

For local development with automatic schema creation, start the app as in section 4. For a database managed with migrations, apply the checked-in migrations from the repository root with the project's interpreter:

```powershell
.\gympilotvenv\Scripts\python.exe -c "from dotenv import load_dotenv; load_dotenv('.env'); from alembic.config import Config; from alembic import command; command.upgrade(Config('alembic.ini'), 'head')"
```

The migration chain creates `integration_events` and then adds call-dispatch timestamps and provider status to `jobs`. If Alembic says `No 'script_location' key found`, check that the current directory is the repository root and that `alembic.ini` is the project file, not a file in `gympilotvenv\Scripts`.

## 4. Start and sign in

```powershell
uvicorn --env-file .env app:app --reload
```

Open `http://127.0.0.1:8000`. Register a gym account to exercise owner features. Sign in with `MASTER_EMAIL` and `MASTER_PASSWORD` for platform-owner features. The background worker runs in the API process; set `WORKER=0` only when intentionally disabling it. Run one application process unless jobs are moved to a separate worker.

## 5. Exercise the main workflows

1. Add a member with **Members** or import a `.csv` / `.xlsx` file using **More tools > Import**.
2. Record a payment and optionally its UPI app, payer ID, and transaction reference.
3. Use **QR** to print the gym code. A member scans, verifies the registered phone with OTP, and approves attendance.
4. Open **More tools > Automations** to see background messages and call jobs. The worker applies consent, opt-out, quiet-hour, duplicate, and retry rules.
5. Open **More tools > Reports**, set a date range and optional member/subscription filters, and export the Excel workbook. Owner workbooks contain only that gym's Members, Payments, Attendance, Automations, and Events data.
6. The platform owner can use the platform **Export Excel** for an all-gym workbook, including the gym directory and platform/member support tickets.
7. Test owner support from **Support**; the platform owner can triage platform tickets and view the platform audit log.

Run the end-to-end smoke checks against a running server:

```powershell
python smoke_test.py
```

Set `BASE` if the server is listening on a different local address, for example `$env:BASE='http://127.0.0.1:8001'`.

## 6. Connect n8n

1. Import `gympilot-n8n.json` into n8n and set the workflow timezone to `Asia/Kolkata`.
2. Configure Header Auth for both GymPilot webhooks using `X-GymPilot-Secret` and a long random secret. Configure the WhatsApp Header Auth and SMTP credentials as needed. Exotel credentials belong only in GymPilot's backend environment.
3. Replace the remaining `PASTE_*` placeholders: WhatsApp phone number ID, `PASTE_PUBLIC_URL`, `PASTE_SECRET`, sender email, and alert email. The GymPilot URL must be publicly reachable from n8n.
4. Activate the workflow and copy the **Production** URLs for `gympilot-job` and `gympilot-event`.
5. Set backend environment variables and restart GymPilot:
   - `N8N_WEBHOOK_URL`: production `gympilot-job` URL.
   - `N8N_EVENT_URL`: production `gympilot-event` URL.
   - `N8N_SECRET`: the same secret used by the n8n webhook credentials and event callback header.
   - `PUBLIC_URL`: public GymPilot origin used for n8n callbacks.
6. Add a consenting test member and confirm the WhatsApp job transitions from `DISPATCHED` to `SENT` (or a visible retry/failure). Check n8n Executions and the GymPilot Reports workbook.

The event workflow posts to `POST /api/n8n/event`. GymPilot checks the shared secret, resolves the gym from its public ID, validates any member ID belongs to that gym, and deduplicates event IDs. Job delivery history is already stored in the `jobs` table. Both sources appear in the **Automations** and **Events** workbook sheets.

For a manual event test, send to n8n's `http://localhost:5678/webhook-test/gympilot-event` only while **Listen for test event** is active. The workflow then forwards the event to GymPilot at `PUBLIC_URL/api/n8n/event`. Use the real gym `public_id` shown by the authenticated `GET /api/profile` response or **View profile**; it is generated when the gym registers (for example, `GYM-10001`), not an arbitrary label such as `test-gym`. The request body needs `event_id`, `public_id`, and `type`; `member_id` is optional but, when supplied, must belong to that gym. See [the end-to-end guide](./end_to_end_run_guide.md) for a copy/paste PowerShell test and troubleshooting.

The job webhook is normally called by GymPilot's background worker, not by a hand-crafted request. To test it, configure the production `N8N_WEBHOOK_URL`, activate the workflow, and create an eligible, consented WhatsApp job in GymPilot. For a test webhook, first use **Listen for test event** and temporarily point `N8N_WEBHOOK_URL` at `http://localhost:5678/webhook-test/gympilot-job`. A job's callback must reference a real GymPilot job currently dispatched through n8n; arbitrary job IDs will be rejected. Leave WhatsApp provider credentials empty to use GymPilot's local mock path instead of attempting a real send.

No Google Sheets credential or spreadsheet is needed for this design. Exports are fresh workbook downloads generated from the database, not a live workbook continuously edited on the user's computer. The optional Google Sheets mirror in Integrations is separate. Gyms with their own Meta WhatsApp credentials continue sending directly from GymPilot so their private tokens are not passed into n8n execution logs.

### Exotel direct-call configuration

Set `EXOTEL_SID`, `EXOTEL_KEY`, `EXOTEL_TOKEN`, `EXOTEL_CALLER_ID`, `EXOTEL_FLOW_URL`, `EXOTEL_WEBHOOK_SECRET`, and `PUBLIC_URL` in the backend environment. `PUBLIC_URL` must be a publicly reachable HTTPS origin; Exotel cannot call `localhost`. GymPilot sends the request to Exotel, stores the returned Call SID, and configures the terminal callback at `/api/webhooks/call`. Exotel's status callback documentation specifies POST fields including `CallSid` and `Status`, supports `StatusCallbackContentType=application/json`, but does not document a signature header. GymPilot therefore uses a per-job HMAC token in the callback URL, checks it against the secret, and then requires an exact match to the stored SID.

The prior deployment put the shared `EXOTEL_WEBHOOK_SECRET` directly in the callback query string. For callbacks from calls already in flight during rollout, the endpoint temporarily accepts that legacy query contract; new calls use the signed per-call `token`. After existing calls have completed and callbacks have drained, remove the legacy compatibility branch in `extras.py`.

The n8n workflow must not contain or activate an Exotel Call node. GymPilot's worker always dispatches `CALL` jobs directly to Exotel regardless of `N8N_WEBHOOK_URL`; n8n handles WhatsApp jobs, email alerts, reports, events, and optional non-critical workflows. A `DISPATCHING` call that remains in that state for more than 15 minutes is marked for manual review rather than automatically redialed, because the provider may have accepted the call before GymPilot lost its response.

## 7. Production checklist

- Use PostgreSQL, HTTPS, a strong `APP_SECRET`, and `AUTO_CREATE=0`.
- Apply and verify Alembic migrations before starting the deployment.
- Configure secrets through the hosting provider, not source files.
- Set all Exotel variables listed above and verify the HTTPS callback endpoint is publicly reachable.
- Set n8n production URLs and a strong shared secret; ensure n8n can reach the app's public URL.
- Configure Meta/Exotel credentials and approved templates/flows before enabling real sends.
- Validate member consent, opt-out handling, retry behavior, callback delivery, and gym-scoped report access.
- Use a persistent host for the FastAPI process and run a single worker-enabled instance unless background processing is separately deployed.

## 8. Package layout

- `app.py`: FastAPI app, shared services, authentication dependencies, and startup.
- `gympilot_core/`: database setup, models, request schemas, audit helpers, and core routes.
- `extras.py`: platform/admin, billing, reports, support, import, and integration routes.
- `static/`: browser UI served by FastAPI.
- `alembic/`: versioned database migrations.
- `docs/`: runbook, diagrams, and business overview.
