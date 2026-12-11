# GymPilot architecture

## Component view

```mermaid
flowchart LR
    Browser[Gym owner / staff / platform owner browser]
    UI[FastAPI-served HTML and JavaScript]
    API[FastAPI app and role-aware API]
    Core[gympilot_core domain models and routes]
    Extra[Platform, reports, support, billing, integrations]
    Worker[In-process background worker]
    DB[(PostgreSQL or SQLite)]
    N8N[n8n automation workflow]
    WA[Meta WhatsApp Cloud API]
    Call[Exotel voice API]
    XLSX[Generated Excel workbook]
    Sheets[Optional Google Sheets mirror]

    Browser --> UI
    UI -->|same-origin /api requests| API
    API --> Core
    API --> Extra
    Core --> DB
    Extra --> DB
    Worker --> DB
    Worker -->|eligible WhatsApp jobs| N8N
    Worker -->|business event webhook| N8N
    N8N --> WA
    N8N -->|delivery callback| API
    N8N -->|event callback with shared secret| API
    Worker -->|direct API call| Call
    Call -->|signed terminal StatusCallback| API
    Extra -->|tenant-scoped query| DB
    Extra --> XLSX
    Worker -. optional mirror .-> Sheets
```

## Message and event lifecycle

1. GymPilot creates `Job` records after applying membership, consent, opt-out, quiet-hour, duplicate, and retry rules.
2. The background worker atomically claims each due job. Eligible WhatsApp jobs may be sent by n8n; call jobs always go directly from GymPilot to Exotel.
3. GymPilot stores the Exotel Call SID and dispatch timestamp, then Exotel posts terminal status to `/api/webhooks/call`. Call failures are retried at most twice; duplicate callbacks do not schedule extra calls.
4. GymPilot emits business events such as member creation, payment, check-in, and failed jobs. n8n forwards the event ID, gym public ID, optional member ID, and masked contact data to `/api/n8n/event`.
5. The event API authenticates with `N8N_SECRET`, resolves the tenant from `public_id`, validates an optional member belongs to that gym, and stores the event idempotently in `integration_events`.
6. On request, GymPilot reads database records into an Excel workbook. Owner exports are scoped to one gym; the platform-owner export can include all gyms.

## Data ownership and spreadsheet behavior

- The application database is the source of truth for members, payments, attendance, jobs, events, tickets, and audit records.
- `Automations` exports are derived from `jobs`; `Events` exports are derived from `integration_events`.
- Gym owners cannot query or export another gym's rows. The platform-owner API has platform-wide authorization.
- Excel files are generated on demand and downloaded as snapshots. There is no shared writeable workbook or external spreadsheet dependency.
- Google Sheets remains an optional mirror configured separately under Integrations.
- The event callback stores masked phone values supplied by GymPilot; normal member/payment reports continue to contain the member details visible to the authorized gym owner.

## Runtime boundaries

- Browser code talks only to same-origin FastAPI routes. It never receives provider or n8n secrets.
- Gym-specific Meta credentials remain encrypted in GymPilot and are sent directly by GymPilot; they are not sent to n8n.
- n8n receives eligible WhatsApp jobs, email/report/event tasks, and status callbacks; it has no Exotel call node in the active workflow. GymPilot does not route `CALL` jobs to n8n.
- Exotel's documented status callback is a POST and does not specify a signature header. GymPilot uses a job-scoped HMAC token plus exact stored Call SID matching; the shared-secret query format is accepted temporarily only for already in-flight calls.
- n8n cannot choose a tenant by database ID. The event API resolves `public_id` server-side.
- Alembic migrations define production schema changes; `AUTO_CREATE=1` is for development convenience.
