# GymPilot End-to-End Run Guide

This guide covers a local Windows development run, the optional n8n integration, webhook tests, and production deployment. WhatsApp and Exotel are optional: the application can be explored in mock mode without provider accounts.

## 1. What runs where

- **GymPilot frontend:** static pages served by FastAPI from `static/`.
- **GymPilot backend:** FastAPI routes, database access, authentication, and a background worker that creates and dispatches automation jobs.
- **Database:** SQLite is suitable for local development; use PostgreSQL and reviewed Alembic migrations in production.
- **n8n (optional):** receives eligible WhatsApp jobs, sends configured messages, returns job status, forwards business events, and can send scheduled reports/alerts.
- **Providers (optional):** Meta WhatsApp Cloud API and Exotel. n8n does not bypass Meta's account, number, token, or template requirements.

Keep the backend as the source of truth for members, consent, job scheduling, tenant scoping, retries, and history. The browser must never call n8n directly or contain integration secrets.

## 2. Prerequisites

- Windows PowerShell
- Python 3.11 or newer
- This repository checked out to `E:\gympilot\gympilot`
- Optional: a running n8n instance at `http://localhost:5678`

Open PowerShell in the repository root and create the environment:

```powershell
py -3 -m venv gympilotvenv
.\gympilotvenv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Create or edit `.env` in the project root. Do not copy real values into source control. For local use, configure at least:

```dotenv
APP_SECRET=<a-long-random-secret>
MASTER_EMAIL=owner@example.com
MASTER_PASSWORD=<a-strong-local-password>
DATABASE_URL=sqlite:///./gympilot.db
AUTO_CREATE=1
OTP_MOCK=1
```

Generate a private app secret in PowerShell:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Keep `WA_TOKEN`, `WA_PHONE_ID`, Exotel credentials, and n8n settings empty until intentionally configuring those integrations. `OTP_MOCK=1` is for development only; the OTP is returned in the development API response rather than sent by SMS.

## 3. Start GymPilot and register a gym

From the repository root:

```powershell
uvicorn --env-file .env app:app --reload
```

Open `http://127.0.0.1:8000`, register a gym, and sign in as its owner. Use `MASTER_EMAIL` and `MASTER_PASSWORD` for platform-owner screens. The worker runs in the API process; run one app process and do not set `WORKER=0` when testing jobs.

Create a test member from **Members**. For real messaging, record explicit member consent; the worker checks consent, opt-outs, quiet hours, gym settings, and current membership state before dispatching. In mock mode, no message is sent to a phone.

To find your actual gym public ID, sign in as the gym owner and inspect **View profile**, or use the authenticated `GET /api/profile` request. The response includes a `public_id`, usually in the form `GYM-10001`. Do not guess it or use a placeholder such as `test-gym`.

## 4. Configure and import the n8n workflow (optional)

1. In n8n, import `gympilot-n8n.json`.
2. Set workflow timezone to `Asia/Kolkata`.
3. Configure Header Auth credentials for **Job Webhook** and **Event Webhook**, using header name `X-GymPilot-Secret` and the same new random secret.
4. Configure the matching backend secret as `N8N_SECRET`. The event persistence and job callback nodes must send that same secret to GymPilot.
5. Replace the workflow placeholders: `PASTE_PUBLIC_URL`, `PASTE_SECRET`, WhatsApp phone number ID, sender email, and alert email. Only configure WhatsApp-specific fields if you have working official Meta credentials and an approved template.
6. To use n8n production URLs, activate the workflow. Copy its Production URLs, which use `/webhook/gympilot-job` and `/webhook/gympilot-event`.
7. Set backend environment values and restart GymPilot:

```dotenv
N8N_WEBHOOK_URL=http://localhost:5678/webhook/gympilot-job
N8N_EVENT_URL=http://localhost:5678/webhook/gympilot-event
N8N_SECRET=<the-same-random-secret>
PUBLIC_URL=<public-HTTPS-origin-of-GymPilot>
```

Use the production URL form only after activating the workflow. If testing a local n8n workflow, click **Listen for test event** and temporarily use `/webhook-test/gympilot-job` or `/webhook-test/gympilot-event`. The test webhook URL only exists while n8n is listening. Do not leave a test URL in production settings.

When n8n is running on the same computer, `localhost:5678` is reachable from the GymPilot backend process. For n8n Cloud or another machine, `N8N_WEBHOOK_URL` must be a URL that the GymPilot host can reach. Separately, n8n must be able to reach GymPilot: use a public HTTPS deployment or secure tunnel for `PUBLIC_URL`; `localhost` on the n8n host is not your GymPilot computer.

## 5. Correct event webhook test

The event webhook has two separate hops:

1. PowerShell sends a test event to n8n's webhook listener.
2. n8n forwards the event to GymPilot's `POST /api/n8n/event`.

The `404 {"detail":"Gym not found"}` response from GymPilot means that hop reached GymPilot, but the submitted `public_id` did not match a gym in its database. Replace the example ID below with your actual ID from **View profile** or `GET /api/profile`.

Enter the secret as a hidden prompt (or set `$env:N8N_SECRET` from your own secure source). Do not type the secret as part of a command:

```powershell
$secureSecret = Read-Host "Enter the current n8n shared secret" -AsSecureString
$secretPtr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureSecret)
try {
    $secret = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($secretPtr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($secretPtr)
}
$url = "http://localhost:5678/webhook-test/gympilot-event"

$body = @{
    event_id = [guid]::NewGuid().ToString("N")
    public_id = "GYM-10001" # Replace with the exact ID returned by GymPilot
    type = "LOCAL_EVENT_TEST"
    member = "TestMember"
    phone = "0000000000"
    detail = "Manual local event webhook test"
} | ConvertTo-Json -Depth 5

Invoke-RestMethod `
    -Uri $url `
    -Method POST `
    -Headers @{"X-GymPilot-Secret" = $secret} `
    -ContentType "application/json" `
    -Body $body
```

Use a new event ID for each test. `member_id` is deliberately omitted so the test does not depend on a member record. If you include it, it must be a real database member ID belonging to the selected gym. A successful response from GymPilot is shaped like `{"ok":true,"id":...}`; n8n's execution should show the event persistence node succeeded.

The API schema expects `event_id`, `public_id`, and `type` (not `event_type`). Optional values are `member_id`, `member`, `phone`, and `detail`. Fields such as `purpose`, `member_name`, `message`, and `event_date` in the original sample are not used by this workflow. The `Read-Host` command prompts for the secret; it is not assigning the quoted prompt text as the secret.

For direct diagnosis without n8n, post the same JSON body to `https://<your-gympilot-host>/api/n8n/event` using the `X-GymPilot-Secret` header. This tests the GymPilot endpoint only; the n8n URL above tests the whole n8n-to-GymPilot event path.

## 6. Run the job webhook

The job webhook is not a general event-ingest endpoint. Normally GymPilot's background worker sends a job to n8n after it has checked eligibility. To exercise that route:

1. In n8n, activate the workflow and configure the production Job Webhook URL, or click **Listen for test event** and temporarily configure the backend to use `http://localhost:5678/webhook-test/gympilot-job`.
2. Set `N8N_WEBHOOK_URL` to that URL and configure `N8N_SECRET`; restart GymPilot after changing environment values.
3. In GymPilot, add a member with WhatsApp consent, then wait for an eligible job or create/queue an appropriate job through the app.
4. Inspect **More tools > Automations** and the n8n **Executions** view.
5. A callback updates a real GymPilot job. Do not invent a `job_id` or manually invoke the callback with an unrelated ID.

The imported workflow's WhatsApp node sends a real template request when fully configured. If no Meta credentials are available, do not enable a real-send test. To exercise the app without Meta or n8n, leave `N8N_WEBHOOK_URL`, `WA_TOKEN`, and `WA_PHONE_ID` unset; GymPilot uses its mock sender for eligible WhatsApp jobs and marks them as mock/sent. Calls also have a local mock path when Exotel credentials are absent. Mock success proves local application flow, not delivery to a phone.

The workflow includes a 9 PM report schedule and email nodes. Set SMTP and recipient details before expecting email delivery. The report endpoint is authenticated with the shared secret.

## 7. Meta verification and messaging options

Meta verification is not required to install GymPilot, run the frontend/backend, test event persistence, or test job lifecycle in mock mode. n8n does not remove that requirement: the imported workflow calls the official Graph API and needs an authorized WhatsApp Business phone number, access token, and approved template.

If Meta's account-verification OTP is not arriving, use Meta's official account recovery/support and available verification options. Confirm the account's phone number and country code, check carrier filtering/blocked short codes, and wait before requesting repeated codes. Do not try to bypass verification or use another business's token/number.

Practical options while blocked:

- Continue local development in mock mode (no external message is sent).
- Use email with configured SMTP for operational notices.
- Use the project's direct Exotel call integration if you have an Exotel account, approved caller ID, flow, and required consent/KYC.
- If SMS is needed, select an authorized SMS provider and implement it as a backend provider integration, including applicable Indian DLT/template and consent requirements.
- Revisit official Meta WhatsApp Cloud API setup once the account verification issue is resolved.

Keep dispatch, consent, retries, job status, and provider credentials in the backend. n8n is optional orchestration; changing to frontend-only sending would expose credentials and bypass backend controls. A future backend provider adapter is appropriate if another approved channel is chosen, but it does not eliminate provider registration or compliance.

## 8. Production checklist

- Deploy the FastAPI app on a persistent host with a public HTTPS URL.
- Use PostgreSQL; set `AUTO_CREATE=0` and apply reviewed Alembic migrations.
- Store `APP_SECRET`, `N8N_SECRET`, provider credentials, and database connection strings in the host's secret manager.
- Set `PUBLIC_URL` to the GymPilot HTTPS origin and confirm n8n can reach it.
- Use activated n8n Production URLs, never `/webhook-test/` URLs.
- Confirm each gym and member ID is correct and member consent is recorded.
- Configure and verify provider templates, delivery callbacks, retry behavior, and opt-out handling before real messaging.
- Run one worker-enabled GymPilot instance unless worker execution is deliberately separated.

## 9. Troubleshooting

| Symptom | Likely cause and next step |
| --- | --- |
| `404 {"detail":"Gym not found"}` from `/api/n8n/event` | `public_id` is wrong or belongs to a different database. Use the exact value from that gym's authenticated profile. |
| `401 Bad secret` | `N8N_SECRET` and the n8n Header Auth/callback secret do not match, or the backend has not been restarted after changing its environment. |
| `404` on `/webhook-test/...` | n8n is not in **Listen for test event** mode, or the test URL/path is wrong. |
| Production webhook returns 404 | Workflow is not active or the Production URL/path was copied incorrectly. |
| `422` from the event endpoint | Check required `event_id`, `public_id`, `type`, their lengths, and JSON content type. |
| `404 Member not found` | The optional `member_id` does not exist or is not in the gym named by `public_id`; omit it for a basic event test. |
| Job is `DISPATCHED`, not `SENT` | Check the n8n execution and WhatsApp provider result; the job callback is what finalizes delivery status. |
| No actual WhatsApp arrives | Mock mode is not delivery. Check official token, phone-number ID, approved template, recipient eligibility, consent, and Meta account setup. |

## 10. Rotate the exposed integration secret

The shared secret included in troubleshooting text should be treated as exposed. Generate a new one and update all places together: GymPilot's `N8N_SECRET`, both n8n webhook Header Auth credentials, and the secret header values on the callback, event-persistence, and report nodes. Restart GymPilot and run a test. Do not paste the replacement into chat, screenshots, workflow exports, or source control.
