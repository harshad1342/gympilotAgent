# Admin guide and troubleshooting

## Platform admin
Sign in with `MASTER_EMAIL`. From Gyms, Plans, Support, Staff and Audit you manage tenants, subscriptions and platform staff roles.
`GET /api/admin/integrations` returns each gym's Exotel status only (no SID, number or secret). There is no screen for it yet.

## Troubleshooting
| Symptom | Check |
|---|---|
| Nothing is sent | Worker running? `GLOBAL_PAUSE`? Gym paused, unverified or subscription expired? |
| Calls show SKIPPED | Read the reason on the job, then the gym's **Calling** page. |
| Invalid Credentials | Re-enter key and token; confirm the region. |
| Calls stay queued | Outside calling hours, a daily limit reached, or `PUBLIC_URL` / `EXOTEL_WEBHOOK_SECRET` missing. |
| Status stuck at in-progress | Exotel cannot reach `PUBLIC_URL`, or the callback secret changed after dialling. |
| "cannot be decrypted" | `ENC_KEY` changed. Restore it, or list the old one in `ENC_KEY_PREVIOUS`. |
| App will not start | On PostgreSQL, `APP_SECRET` must be at least 32 random characters. |
| Member gets no OTP | `OTP_MOCK=0` needs working WhatsApp credentials. |
