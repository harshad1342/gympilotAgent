# GymPilot business overview

## Product purpose

GymPilot is a multi-tenant operations tool for independent gyms. It centralizes member records, membership dates, attendance, payment receipts, consent-aware reminders, owner reporting, and support conversations. QR-based attendance makes check-in explicit for the member while preserving a searchable record for the gym.

## Value proposition

- **Gym owners:** one workspace for membership, attendance, payments, customer support, and operational reporting.
- **Members:** phone-verified self-service for membership information, QR attendance approval, and private support requests.
- **Platform operator:** cross-gym administration, platform plans, issue triage, audit visibility, and subscription oversight.
- **Operations:** automatic reminders and status tracking through the in-process worker, with n8n orchestration for WhatsApp, reports, email, and other non-call workflows.

## Operating model

1. Gym owners register and maintain their gym profile.
2. Owners or permitted staff add members manually or import validated CSV/XLSX data.
3. Payments and attendance are recorded against the gym's members.
4. The background worker creates eligible reminder jobs. Consent, opt-out, quiet-hour, deduplication, retry, and membership checks are enforced by GymPilot.
5. GymPilot dispatches eligible voice calls directly to Exotel and records call status. n8n can deliver eligible WhatsApp messages and run reports, email alerts, and other optional workflows; it never initiates GymPilot-managed calls.
6. Owners download date- and member-filtered reports. The platform operator can export cross-gym data for authorized operational purposes.
7. Gym and platform support tickets follow distinct queues; audit records support accountability for platform-visible changes.

## Revenue model

GymPilot supports a trial and configurable monthly/yearly gym subscription plans. The platform owner publishes the available plans and prices. A gym's paid term should be activated only after the configured payment gateway's signed webhook confirms payment. Renewals are currently initiated manually; do not describe them as recurring billing.

## Service and data boundaries

- Tenant ownership is enforced in API queries and export generation.
- The platform owner has cross-gym access; gym owners are restricted to their own gym.
- Member contact information is personal data. Limit staff permissions, use provider consent, configure retention, protect backups, and keep secrets in the deployment secret store.
- Audit logs are read-only to the platform owner and are not an arbitrary SQL console.
- Database records are canonical. Generated workbooks are point-in-time downloads; Google Sheets, if configured, is only an optional mirror.

## Operational measures

Useful measures include active and expired memberships, new memberships, payments collected, attendance/check-ins, failed delivery jobs, open support tickets, subscription renewals, and response time. Date-filtered dashboards and exports help compare these measures over a selected period.

## Product limitations to communicate

- OTP delivery in development can use mock mode; production needs a configured provider.
- Real WhatsApp delivery requires the configured Meta account and approved templates. Real calls require the configured Exotel account and voice flow. Both require member consent and applicable regulatory compliance.
- Local Excel export is generated when requested; it is not a live file continuously synchronized to the owner's computer.
- The background worker runs in the API process by default, so deploy a single worker-enabled application instance unless processing is separated.
