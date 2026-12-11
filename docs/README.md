# GymPilot documentation

- [End-to-end runbook](runbook.md): local setup, database migration, n8n configuration, deployment, and smoke tests.
- [Architecture](architecture.md): system boundaries, data flow, spreadsheet exports, and tenant privacy.
- [Use cases](use-cases.md): owner, member, staff, and platform-owner workflows.
- [Business overview](business-overview.md): roles, operating model, subscriptions, support, and key measures.

GymPilot's database is the source of truth. Excel workbooks are generated on demand from database records. n8n messaging jobs and events are included in the applicable gym-owner and platform-owner exports; no shared Google Sheet is required.
