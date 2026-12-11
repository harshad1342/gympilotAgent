# GymPilot use cases

## Actors and workflows

```mermaid
flowchart LR
    Owner[Gym owner]
    Staff[Gym staff]
    Member[Gym member]
    Platform[GymPilot project owner]
    API[GymPilot backend and worker]
    N8N[n8n workflow]
    Exotel[Exotel voice service]

    Owner --> U1((Manage gym profile and team))
    Owner --> U2((Add and import members))
    Owner --> U3((Record payments and receipts))
    Owner --> U4((Review attendance and QR check-ins))
    Owner --> U5((Review automations and reports))
    Owner --> U6((Raise platform support ticket))
    Staff --> U2
    Staff --> U4
    Staff --> U5
    Member --> U7((Verify phone and approve QR check-in))
    Member --> U8((View own membership and payments))
    Member --> U9((Raise private gym support ticket))
    Platform --> U10((Manage gyms, plans and platform staff))
    Platform --> U11((Triage support and inspect audit log))
    Platform --> U12((Export cross-gym platform workbook))
    API --> U13((Initiate eligible calls directly))
    Exotel --> U14((Post call status callback))
    N8N --> U15((Deliver eligible WhatsApp jobs))
    N8N --> U16((Post delivery callbacks and events))
    Owner --> U17((Download gym-only Excel workbook))
    U5 --> U13
    U5 --> U15
    U15 --> U16
    U16 --> U5
```

## Role boundaries

| Actor | Allowed scope |
| --- | --- |
| Gym owner | Own gym profile, members, payments, attendance, jobs, events, reports, team, and support conversations. |
| Gym staff | Only actions granted by the owner; access is enforced by API permissions. |
| Gym member | Own account, own payments/visits, and own private support tickets after phone verification. |
| Platform staff | Platform features permitted by the assigned role; no implied full owner access. |
| Platform owner | Cross-gym management, platform support, platform audit log, and all-gym export. |
| n8n | Delivers eligible WhatsApp jobs, handles scheduled reports/email, reports outcomes, and forwards authenticated events; it does not initiate calls or read the application database. |

## Core flow: QR attendance

1. Owner prints the gym's QR code.
2. Member scans it and enters the phone number registered with the gym.
3. GymPilot issues and verifies an OTP, then shows the check-in approval step.
4. Member explicitly approves. GymPilot records one attendance row per member per day.
5. The event can be forwarded through n8n; the database remains authoritative.

## Core flow: support

Members raise private gym tickets from their authenticated member portal. The gym team handles those tickets. Platform support tickets are a separate channel for gym owners; only the platform team handles them. Ticket lists and message threads are scoped by the owning gym and role.
