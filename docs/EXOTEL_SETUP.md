# Exotel calls (your gym's own account)

Calls are placed from **your gym's Exotel account and caller ID**; Exotel bills you directly. There is no GymPilot account or environment-variable fallback.

1. Open **Calling** and enter your Exotel SID, API key, API token, caller ID (your gym's ExoPhone) and region.
2. Press *Verify and save*. Credentials are stored encrypted (`ENC_KEY` required).
3. Set `PUBLIC_URL` (HTTPS) and `EXOTEL_WEBHOOK_SECRET` on the server so call results reach GymPilot.

Until a gym connects Exotel its call jobs are skipped and the owner is alerted. Calls respect member consent, calling hours, retries and daily limits.
