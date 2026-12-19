# Architecture

![GymPilot architecture](diagrams/architecture.svg)

| Step | What happens |
|---|---|
| 1 | Owners, staff, members and the GymPilot team open the single-page web app. |
| 2 | The FastAPI app serves the UI and a role-aware REST API. Every query is scoped to one gym; an expired plan freezes the gym. |
| 3 | Data lives in PostgreSQL/SQLite (Alembic migrations). A worker loop scans members, queues reminders, sends the daily report and runs backups. |
| 4 | Messages leave through **the gym's own** WhatsApp number, Exotel account, mailbox (or the relay, with Reply-To set to the owner) and Google Drive. There is no GymPilot WhatsApp or Exotel fallback. A gym that has not connected a channel is skipped and alerted. |
| 5 | WhatsApp/Exotel callbacks update delivery status; Razorpay handles the gym's plan payment; problems raise alerts and support tickets. |

Source: `diagrams/architecture.svg` (hand-editable SVG; PNG copy alongside).
