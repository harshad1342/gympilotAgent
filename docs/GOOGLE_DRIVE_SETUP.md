# Google Drive daily reports

## Setup
1. Google Cloud Console: create a project and enable the **Google Drive API**.
2. OAuth consent screen: scopes `openid`, `email`, `.../auth/drive.file`. Publish the app; in "Testing" status refresh tokens expire after 7 days.
3. Create an OAuth client (Web application). Redirect URI: `https://<domain>/api/integrations/google-drive/callback`.
4. Configure the OAuth web-client variables in `.env` (see `.env.example`). On Render, set these on **both** `gympilot-web` and `gympilot-worker`:
   - `GOOGLE_DRIVE_ENABLED=true`
   - `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` from the Google OAuth web client
   - `GOOGLE_REDIRECT_URI=https://<your-render-domain>/api/integrations/google-drive/callback` (must exactly match the authorized redirect URI in Google Cloud)
   - `TOKEN_ENCRYPTION_KEY`, generated with `python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`. Use the **same key** on both services and keep it stable; losing it forces every gym to reconnect.
   The Render blueprint groups these OAuth settings so they are shared by the web service and worker. After setting them, redeploy/restart both services.
5. Optional Sheets database mirror: set `GOOGLE_SERVICE_ACCOUNT_JSON` (or the supported alias `GOOGLE_SA_JSON`) to one complete valid JSON object, or set `GOOGLE_SERVICE_ACCOUNT_FILE` to a JSON file path. If local dotenv parsing rejects multiline JSON, use the file option or a single-line JSON value. Also set `GOOGLE_BACKUP_SHEET_ID` if using a central backup sheet. Share each target spreadsheet with the service-account email with Editor access. This is separate from owner Drive OAuth and does not enable the Drive connection.
6. `pip install -r requirements.txt`, then `alembic upgrade head` if `AUTO_CREATE=0`.
7. API: `WORKER=0 uvicorn --env-file .env app:app`. Worker: `python worker.py`. Or leave `WORKER=1` and skip the separate worker.

## Behaviour
- Path: `GymPilot/<gym>/yyyy/mm/dd/yyyy_mm_dd_<gym>.xlsx`, one workbook per gym per local day.
- Today is written at the report time and finalised after midnight. Missed days older than yesterday need a manual re-sync.
- Temporary failures retry with exponential backoff (5 attempts). Revoked access shows "Reconnection required".
- The app sees only files it created (`drive.file`).
- The OAuth callback tests Drive API access before it marks a gym as connected. A successful sign-in alone is not enough.

## Columns left blank (GymPilot does not collect them yet)
Email, gender, registration source, preferred language, check-in/out time, voice template, call duration, completed/delivered time.
Membership ID is the member code. Renewals are not tracked separately. Member details reflect the time of generation.

## Not verified
Database sync, routes, migration and a real Google account have not been run. Test with one gym first.

## Google Sheets mirror: step by step
1. Platform owner: Google Cloud Console > create a project > enable **Google Sheets API** > IAM > Service accounts > create one > Keys > **Add key (JSON)**. Save the file as `secrets/google-service-account.json` and set `GOOGLE_SERVICE_ACCOUNT_FILE=secrets/google-service-account.json` in `.env`.
2. Gym owner: create a Google Sheet, copy its ID (`/spreadsheets/d/<ID>/edit`), **Share** it with the service account's `client_email` (shown in the app under Google Sheets mirror) as Editor.
3. In GymPilot > Automations > Google Sheets mirror: paste the ID, **Save sheet ID**, **Sync all existing data**.
