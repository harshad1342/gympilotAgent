# WhatsApp (your gym's own number)

Reminders and the owner summary are sent from **your gym's Meta WhatsApp Business number**, never from GymPilot's.

1. In Meta Business, create a WhatsApp Business account, add your number and an approved template (default name `gym_alert`).
2. Copy the **Phone Number ID** and a **permanent access token**.
3. In GymPilot open **Automations > Your WhatsApp number** and press *Verify and save*. GymPilot asks Meta for the number and shows it as "Sending from".
4. The token is stored encrypted (set `ENC_KEY` to a Fernet key in production) and is never shown again.

Not connected? WhatsApp jobs are skipped with the reason "WhatsApp number not connected" and the owner gets an alert.

Server flags: `WA_MOCK=1` pretends to send (local development only); `ALLOW_PLATFORM_CHANNELS=1` lets a single-tenant, self-hosted install use `WA_TOKEN`/`WA_PHONE_ID` for gyms with no number of their own. Leave both off for a multi-gym SaaS.
