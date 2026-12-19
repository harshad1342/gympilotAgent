"""Google Sheets mirror for GymPilot's database.

The database is authoritative. A gym's configured sheet and the optional central
GymPilot backup sheet are write-through mirrors used for owner visibility and backup.
"""

import json
import logging
import os

from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


MEMBER_HEADERS = [
    "GymPilot Member ID",
    "Member Code",
    "Name",
    "Phone",
    "Membership Plan",
    "Amount",
    "Join Date",
    "Expiry",
    "Last Visit",
    "WhatsApp Consent",
    "Call Consent",
    "Opted Out",
    "Last Response",
    "Updated At",
]
PAYMENT_HEADERS = [
    "GymPilot Payment ID",
    "Member ID",
    "Member Code",
    "Name",
    "Phone",
    "Membership Plan",
    "Amount",
    "Method",
    "UPI ID",
    "UPI App",
    "Transaction ID",
    "Paid On",
    "Updated At",
]
BACKUP_MEMBER_HEADERS = [
    "Backup Key",
    "Gym ID",
    "Gym Public ID",
    "Gym Name",
    *MEMBER_HEADERS,
]
BACKUP_PAYMENT_HEADERS = [
    "Backup Key",
    "Gym ID",
    "Gym Public ID",
    "Gym Name",
    *PAYMENT_HEADERS,
]


class GoogleSheetsError(Exception):
    pass


logger = logging.getLogger(__name__)
_missing_credentials_logged = False


def _credentials():
    global _missing_credentials_logged
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raw = os.getenv("GOOGLE_SA_JSON", "").strip()
    path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
    try:
        if raw:
            info = json.loads(raw)
        elif path:
            with open(path, encoding="utf-8") as source:
                info = json.load(source)
        else:
            if not _missing_credentials_logged:
                logger.warning(
                    "Google Sheets service account configuration is missing; set "
                    "GOOGLE_SERVICE_ACCOUNT_JSON, GOOGLE_SA_JSON, or GOOGLE_SERVICE_ACCOUNT_FILE."
                )
                _missing_credentials_logged = True
            raise GoogleSheetsError(
                "Google service account is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON, "
                "GOOGLE_SA_JSON, or GOOGLE_SERVICE_ACCOUNT_FILE."
            )
        return service_account.Credentials.from_service_account_info(
            info,
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
    except (json.JSONDecodeError, OSError, ValueError, GoogleAuthError) as error:
        raise GoogleSheetsError("Google service account credentials are invalid.") from error


def service_account_email():
    """The address a gym owner must share their Google Sheet with ('' when no service account is configured)."""
    try:
        return _credentials().service_account_email
    except Exception:
        return ""


def _service():
    try:
        return build("sheets", "v4", credentials=_credentials(), cache_discovery=False)
    except (OSError, ValueError, GoogleAuthError) as error:
        raise GoogleSheetsError("Google Sheets client could not be initialized.") from error


def _targets(gym):
    targets = []
    if gym.google_sheet_id:
        targets.append(("gym", gym.google_sheet_id))
    backup_id = os.getenv("GOOGLE_BACKUP_SHEET_ID", "").strip()
    if backup_id:
        targets.append(("backup", backup_id))
    return targets


def _ensure_tab(service, spreadsheet_id, title, headers):
    try:
        spreadsheet = service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
        sheets = spreadsheet.get("sheets", [])
        if not any(sheet.get("properties", {}).get("title") == title for sheet in sheets):
            service.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": [{"addSheet": {"properties": {"title": title}}}]},
            ).execute()
        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"{title}!A1",
            valueInputOption="RAW",
            body={"values": [headers]},
        ).execute()
    except HttpError as error:
        raise GoogleSheetsError(
            f"Google Sheets could not open or create tab '{title}' "
            f"(HTTP {error.resp.status})."
        ) from error


def _upsert(service, spreadsheet_id, title, key, row):
    try:
        existing = service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id,
            range=f"{title}!A:A",
        ).execute().get("values", [])
        row_number = next(
            (index + 1 for index, values in enumerate(existing) if values and values[0] == key),
            None,
        )
        values = service.spreadsheets().values()
        if row_number is None:
            values.append(
                spreadsheetId=spreadsheet_id,
                range=f"{title}!A1",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body={"values": [row]},
            ).execute()
        else:
            values.update(
                spreadsheetId=spreadsheet_id,
                range=f"{title}!A{row_number}",
                valueInputOption="RAW",
                body={"values": [row]},
            ).execute()
    except HttpError as error:
        raise GoogleSheetsError(
            f"Google Sheets write failed for tab '{title}' (HTTP {error.resp.status})."
        ) from error


def member_row(member):
    return [
        member.id,
        member.code,
        member.name,
        member.phone,
        member.plan,
        member.amount,
        str(member.join_date),
        str(member.expiry),
        str(member.last_visit or ""),
        member.consent_wa,
        member.consent_call,
        member.opted_out,
        member.last_response_text or "",
        member.updated_at.isoformat() if getattr(member, "updated_at", None) else "",
    ]


def payment_row(payment, member):
    return [
        payment.id,
        member.id,
        member.code,
        member.name,
        member.phone,
        member.plan,
        payment.amount,
        payment.method,
        payment.upi_id,
        payment.upi_app,
        payment.transaction_id or "",
        str(payment.paid_on),
        payment.updated_at.isoformat() if getattr(payment, "updated_at", None) else "",
    ]


def _backup_member_row(gym, member):
    return [f"{gym.id}:{member.id}", gym.id, gym.public_id, gym.name, *member_row(member)]


def _backup_payment_row(gym, payment, member):
    return [
        f"{gym.id}:{payment.id}",
        gym.id,
        gym.public_id,
        gym.name,
        *payment_row(payment, member),
    ]


def sync_member(gym, member):
    targets = _targets(gym)
    if not targets:
        return {"status": "NOT_CONFIGURED", "targets": []}
    service = _service()
    results = []
    for kind, spreadsheet_id in targets:
        headers = BACKUP_MEMBER_HEADERS if kind == "backup" else MEMBER_HEADERS
        _ensure_tab(service, spreadsheet_id, "Members", headers)
        key = f"{gym.id}:{member.id}" if kind == "backup" else str(member.id)
        row = _backup_member_row(gym, member) if kind == "backup" else member_row(member)
        _upsert(service, spreadsheet_id, "Members", key, row)
        results.append(kind)
    return {"status": "SYNCED", "targets": results}


def sync_payment(gym, member, payment):
    targets = _targets(gym)
    if not targets:
        return {"status": "NOT_CONFIGURED", "targets": []}
    service = _service()
    results = []
    for kind, spreadsheet_id in targets:
        headers = BACKUP_PAYMENT_HEADERS if kind == "backup" else PAYMENT_HEADERS
        _ensure_tab(service, spreadsheet_id, "Payments", headers)
        key = f"{gym.id}:{payment.id}" if kind == "backup" else str(payment.id)
        row = _backup_payment_row(gym, payment, member) if kind == "backup" else payment_row(payment, member)
        _upsert(service, spreadsheet_id, "Payments", key, row)
        results.append(kind)
    return {"status": "SYNCED", "targets": results}


def sync_all(db, gym):
    from sqlalchemy import select

    from gympilot_core.models import Member, Payment

    targets = _targets(gym)
    if not targets:
        return {"status": "NOT_CONFIGURED", "targets": []}
    service = _service()
    for kind, spreadsheet_id in targets:
        member_headers = BACKUP_MEMBER_HEADERS if kind == "backup" else MEMBER_HEADERS
        payment_headers = BACKUP_PAYMENT_HEADERS if kind == "backup" else PAYMENT_HEADERS
        _ensure_tab(service, spreadsheet_id, "Members", member_headers)
        _ensure_tab(service, spreadsheet_id, "Payments", payment_headers)
        for member in db.scalars(select(Member).where(Member.gym_id == gym.id)):
            key = f"{gym.id}:{member.id}" if kind == "backup" else str(member.id)
            row = _backup_member_row(gym, member) if kind == "backup" else member_row(member)
            _upsert(service, spreadsheet_id, "Members", key, row)
        for payment in db.scalars(select(Payment).where(Payment.gym_id == gym.id)):
            member = db.get(Member, payment.member_id)
            if not member:
                continue
            key = f"{gym.id}:{payment.id}" if kind == "backup" else str(payment.id)
            row = _backup_payment_row(gym, payment, member) if kind == "backup" else payment_row(payment, member)
            _upsert(service, spreadsheet_id, "Payments", key, row)
    return {"status": "SYNCED", "targets": [kind for kind, _ in targets]}
