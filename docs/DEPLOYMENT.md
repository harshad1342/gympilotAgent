# Deploying on Render with Neon

## Services
| Service | Build | Start |
|---|---|---|
| Web | `pip install -r requirements.txt` | `gunicorn -k uvicorn.workers.UvicornWorker -w 2 -b 0.0.0.0:$PORT app:app` with `WORKER=0` |
| Worker | same | `python worker.py` |
| Database | Neon PostgreSQL | |

`render.yaml` describes both services. It must sit at the repository root Render reads.

## First deployment
1. Create the Neon database (same region as Render) and copy its connection string.
2. Generate two keys, once, and back them up:
   `python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`
   Use one for `ENC_KEY`, one for `TOKEN_ENCRYPTION_KEY`.
3. Create the Blueprint and fill in the variables marked `sync: false`. Web and worker must share `APP_SECRET`, `ENC_KEY`, `TOKEN_ENCRYPTION_KEY`, `EXOTEL_WEBHOOK_SECRET`, `DATABASE_URL` and `PUBLIC_URL`. The Google Drive OAuth client ID, secret, callback URI, and token encryption key are in the shared Render environment group.
4. Set Google Drive's `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` and `TOKEN_ENCRYPTION_KEY` in that group. Use `https://<your-render-domain>/api/integrations/google-drive/callback` as the callback and register that exact URI in Google Cloud. The same token encryption key must be shared by the web service and worker. `GOOGLE_SA_JSON` is only an alias for the optional Sheets service-account setting; it does not configure owner Drive OAuth. See [Google Drive setup](./GOOGLE_DRIVE_SETUP.md).
5. Add WhatsApp, Razorpay and SMTP variables (see `.env.example`) to the relevant services.
6. The pre-deploy step runs `alembic upgrade head`. Then check `/health` and both services' logs.

**Upgrading from v6:** back up the database first, set `ENC_KEY` (if you already used a derived key for gym WhatsApp tokens, owners must re-enter them), remove the old `EXOTEL_SID/KEY/TOKEN/CALLER_ID/FLOW_URL` variables, and ask each owner to set up **Calling**. Until then their calls are skipped, not queued.
If your database was created by `AUTO_CREATE=1` and has no `alembic_version` table, run `alembic stamp 20261218_01` once before `alembic upgrade head`.

## Rollback
Redeploy the previous build in Render. The new tables are additive, so older code ignores them; do not downgrade the database unless needed (`alembic downgrade 20261218_01` deletes saved Exotel settings and call history). For data problems restore from a Neon branch or point-in-time restore.

## Free tier limits
Free web services sleep after 15 idle minutes and cannot run pre-deploy commands reliably as production hosting; background workers have no free plan. Reminders and reports will not run without the worker. Check current pricing on Render and Neon before launch.

## Scaling later
Add web replicas first (keep `WORKER=0`). Login and OTP rate limits are held in memory per process, so move them to the database or a shared store before relying on them across replicas. Run a single worker until you have load-tested more. See `GLOBAL_SAAS_READINESS.md`.
