"""Google Drive connection, daily report sync and API routes."""
import datetime as dt, json, logging, os, secrets, threading
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
import requests
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from app import SECRET, SL, owner, today as app_today
from . import drive_core as core, reminders, voice
from .audit import record_audit
from .database import get_db, now
from .models import Attendance, DriveConnection, DriveFolder, DriveSync, Job, Member, Payment

router = APIRouter(prefix="/integrations/google-drive")
SCOPES = "openid email https://www.googleapis.com/auth/drive.file"
TOKEN_URL = "https://oauth2.googleapis.com/token"
logger = logging.getLogger(__name__)
_last_missing_settings = None

def missing_settings():
    return [
        key for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI", "TOKEN_ENCRYPTION_KEY")
        if not os.getenv(key, "").strip()
    ]

def configured():
    global _last_missing_settings
    missing = tuple(missing_settings())
    if missing and missing != _last_missing_settings:
        logger.warning("Google Drive configuration is incomplete; missing environment variables: %s",
                       ", ".join(missing))
    _last_missing_settings = missing
    return os.getenv("GOOGLE_DRIVE_ENABLED", "true").lower() == "true" and not missing

def _probe_drive_api(drive):
    response = drive.call("GET", core.FILES, params={"pageSize": 1, "fields": "files(id)"})
    core.check(response)

def verify_drive_api(access_token):
    """Only allow OAuth connections after a real Drive API request succeeds."""
    _probe_drive_api(core.Drive(access_token))

def reported_status(db, connection, is_configured):
    if not connection:
        return "NOT_CONNECTED"
    if connection.status != "CONNECTED":
        return connection.status
    if not is_configured:
        return "RECONNECT"
    try:
        _probe_drive_api(client(db, connection))
    except core.DriveError as error:
        if error.reconnect or error.permanent:
            connection.status = "RECONNECT"
            db.commit()
        return "RECONNECT"
    return "CONNECTED"

def box():
    return Fernet(os.environ["TOKEN_ENCRYPTION_KEY"])

def token_call(**data):
    try:
        r = requests.post(TOKEN_URL, timeout=20, data={"client_id": os.environ["GOOGLE_CLIENT_ID"],
                          "client_secret": os.environ["GOOGLE_CLIENT_SECRET"], **data})
    except requests.RequestException:
        raise core.DriveError("Google sign-in is unreachable")
    return core.check(r).json()

def client(db, c):
    if c.status != "CONNECTED":
        raise core.DriveError("Google Drive is not connected", True)
    try:
        if not c.access_token or c.token_expiry <= now() + dt.timedelta(minutes=2):
            t = token_call(grant_type="refresh_token", refresh_token=box().decrypt(c.refresh_token.encode()).decode())
            c.access_token = box().encrypt(t["access_token"].encode()).decode()
            c.token_expiry = now() + dt.timedelta(seconds=t.get("expires_in", 3600))
            db.commit()
        return core.Drive(box().decrypt(c.access_token.encode()).decode())
    except InvalidToken:
        raise core.DriveError("Stored Google token cannot be decrypted. Reconnect.", True, True)

def folder(db, drive, gym_id, key, name, parent):
    row = db.scalar(select(DriveFolder).where(DriveFolder.gym_id == gym_id, DriveFolder.key == key))
    shared = "root" if key == "root" else f"g{gym_id}:{key}"
    fid = drive.ensure_folder(shared, name, parent, row.folder_id if row else None)
    if not row:
        row = DriveFolder(gym_id=gym_id, key=key, name=name)
        db.add(row)
    row.folder_id, row.parent_id = fid, parent or ""
    db.commit()
    return fid

def collect(db, gym, day, tz):
    start, end = core.bounds(day, tz)
    local = lambda v: v.replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo(tz)).replace(tzinfo=None) if v else ""
    members = {m.id: m for m in db.scalars(select(Member).where(Member.gym_id == gym.id))}
    rows = {name: [] for name in core.SHEETS}
    for a in db.scalars(select(Attendance).where(Attendance.gym_id == gym.id, Attendance.day == day)):
        m = members[a.member_id]
        rows["Attendance"].append([a.id, m.id, m.name, m.phone, m.code, m.plan, a.day, "", "", "Present", gym.name, ""])
    window = max(reminders.expiry_days() + [7])
    for m in members.values():
        if m.join_date == day:
            rows["New Members"].append([m.id, m.name, m.phone, "", "", m.join_date, m.plan, m.join_date, m.expiry, "", voice.LANGUAGES[voice.language(m.language)], gym.name, ""])
        left = (m.expiry - day).days
        if -7 <= left <= window:
            status = "Expiring today" if left == 0 else "Expiring soon" if left > 0 else "Expired"
            rows["Membership Expiring"].append([m.id, m.name, m.phone, m.code, m.plan, m.join_date, m.expiry, left,
                                                status, "Renewal pending", gym.name])
    jobs = select(Job).where(Job.gym_id == gym.id, or_((Job.created >= start) & (Job.created < end),
                             (Job.dispatched_at >= start) & (Job.dispatched_at < end)))
    for j in db.scalars(jobs):
        m = members.get(j.member_id)
        if not m:
            continue
        ref = j.provider.split(":", 1)[1] if ":" in j.provider else ""
        head = [j.id, m.id, m.name, m.phone, j.purpose]
        if j.kind == "CALL":
            rows["Calls"].append(head + [voice.LANGUAGES[voice.language(m.language)], "", ref, j.status, "" if j.duration is None else j.duration, local(j.dispatched_at), "", j.error])
        else:
            delivered = j.error if j.error in ("delivered", "read") else ""
            rows["WhatsApp"].append(head + ["", "", ref, delivered or j.status, local(j.dispatched_at), "",
                                            "" if delivered else j.error])
    return rows

def sheet_rows(db, gym, day):
    """Rows for every tab of the live Google Sheet; the database stays the source of truth."""
    since = day - dt.timedelta(days=90)
    members = {m.id: m for m in db.scalars(select(Member).where(Member.gym_id == gym.id))}
    rows = {tab: [] for tab in core.SHEET_TABS}
    window = max(reminders.expiry_days() + [7])
    for m in members.values():
        left = (m.expiry - day).days
        if m.join_date >= since:
            rows["New Members"].append([m.join_date, m.id, m.name, m.phone, m.plan, m.amount, m.expiry])
        if left < 0:
            rows["Expired"].append([m.id, m.name, m.phone, m.plan, m.expiry, -left])
        elif left <= window:
            rows["Expiring"].append([m.id, m.name, m.phone, m.plan, m.expiry, left])
        if "personal" in m.plan.lower() or "pt" in m.plan.lower().split():
            rows["Personal Training"].append([m.id, m.name, m.phone, m.plan, m.expiry])
        seen = m.last_visit or m.join_date
        if left >= 0 and (day - seen).days >= gym.inactive_days:
            rows["Inactive Members"].append([m.id, m.name, m.phone, seen, (day - seen).days])
    for a in db.scalars(select(Attendance).where(Attendance.gym_id == gym.id, Attendance.day >= since).order_by(Attendance.day)):
        m = members.get(a.member_id)
        if m:
            rows["Attendance"].append([a.day, "", m.id, m.name, m.phone, m.code, m.plan])
    for p in db.scalars(select(Payment).where(Payment.gym_id == gym.id, Payment.paid_on >= since).order_by(Payment.paid_on)):
        if p.member_id in members:
            rows["Payments"].append([p.paid_on, p.member_id, members[p.member_id].name, p.amount, p.method])
    return rows

def sync_sheet(db, gym, c, drive, folder_id, day):
    """Create the gym's Google Sheet once, then rebuild every tab from the database."""
    item = drive.ensure_spreadsheet(f"g{gym.id}:sheet", f"GymPilot Data - {core.folder_name(gym.name)}", folder_id, c.sheet_id or None)
    c.sheet_id, c.sheet_url = item["id"], item.get("webViewLink", "")
    db.commit()
    for tab, rows in sheet_rows(db, gym, day).items():
        drive.write_tab(c.sheet_id, tab, rows)

def append_attendance(gym_id, member_id):
    """QR scan: add one row to the Attendance tab right away (best effort, off the request thread)."""
    def work():
        with SL() as db:
            c = db.scalar(select(DriveConnection).where(DriveConnection.gym_id == gym_id))
            m = db.get(Member, member_id)
            if not (c and m and c.sheet_id and c.enabled and c.status == "CONNECTED" and configured()):
                return
            try:
                local = dt.datetime.now(ZoneInfo(c.timezone))
                client(db, c).append_row(c.sheet_id, "Attendance", [local.date(), local.strftime("%H:%M"), m.id, m.name, m.phone, m.code, m.plan])
            except Exception:
                pass  # the nightly rebuild restores any missed row
    threading.Thread(target=work, daemon=True).start()

def sync_day(db, gym, c, day):
    """Claim (gym, day), build the workbook and create or update it in Drive."""
    log = db.scalar(select(DriveSync).where(DriveSync.gym_id == gym.id, DriveSync.day == day))
    if not log:
        db.add(DriveSync(gym_id=gym.id, day=day, status="NEW"))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        log = db.scalar(select(DriveSync).where(DriveSync.gym_id == gym.id, DriveSync.day == day))
    claimed = db.execute(update(DriveSync).where(
        DriveSync.id == log.id,
        or_(DriveSync.status != "RUNNING", DriveSync.started_at < now() - dt.timedelta(minutes=10)),
    ).values(status="RUNNING", started_at=now())).rowcount
    db.commit()
    if not claimed:
        return log
    db.refresh(log)
    try:
        drive = client(db, c)
        parent = folder(db, drive, gym.id, "root", "GymPilot", None)
        c.root_folder_id = parent
        name = core.folder_name(gym.name)
        gym_folder = None
        for key, title in (("gym", name), (f"y{day:%Y}", f"{day:%Y}"), (f"m{day:%Y%m}", f"{day:%m}"),
                           (f"d{day:%Y%m%d}", f"{day:%d}")):
            parent = folder(db, drive, gym.id, key, title, parent)
            gym_folder = gym_folder or parent
        rows = collect(db, gym, day, c.timezone)
        log.file_name = f"{day:%Y_%m_%d}_{name}.xlsx"
        item = drive.put_file(f"g{gym.id}:f{day:%Y%m%d}", log.file_name, parent, core.build_workbook(rows), log.file_id)
        log.file_id, log.url = item["id"], item.get("webViewLink", "")
        log.counts = json.dumps({k: len(v) for k, v in rows.items()})
        log.status, log.error, log.attempts, log.next_retry = "SUCCESS", "", 0, None
        try:
            sync_sheet(db, gym, c, drive, gym_folder, day)
        except core.DriveError as exc:  # the workbook is safe; report the Sheet problem without failing the day
            log.error = "Google Sheet: " + str(exc)[:150]
        log.completed_at = c.last_sync_at = now()
    except Exception as exc:
        db.rollback()
        known = isinstance(exc, core.DriveError)
        log.attempts += 1
        log.status, log.error = "FAILED", str(exc)[:200] if known else "Report generation failed"
        give_up = (known and exc.permanent) or log.attempts >= 5
        log.next_retry = None if give_up else now() + dt.timedelta(minutes=5 * 2 ** log.attempts)
        if known and exc.reconnect:
            c.status = "RECONNECT"
    db.commit()
    return log

def run_due(db, gym):
    """Worker hook. Failures are recorded and never block messaging."""
    c = db.scalar(select(DriveConnection).where(DriveConnection.gym_id == gym.id))
    if gym.suspended or not configured() or not c or c.status != "CONNECTED" or not c.enabled:
        return
    for day, cutoff in core.due_dates(now(), c.timezone, c.report_time, c.connected_at):
        log = db.scalar(select(DriveSync).where(DriveSync.gym_id == gym.id, DriveSync.day == day))
        if log and log.status == "SUCCESS" and log.completed_at >= cutoff:
            continue
        if log and log.status == "FAILED" and (not log.next_retry or log.next_retry > now()):
            continue
        sync_day(db, gym, c, day)

def connection(db, gym):
    return db.scalar(select(DriveConnection).where(DriveConnection.gym_id == gym.id))

def view(x):
    return {"id": x.id, "date": str(x.day), "workbook": x.file_name, "status": x.status, "error": x.error,
            "url": x.url, "counts": json.loads(x.counts or "{}"),
            "completed_at": x.completed_at.isoformat() + "Z" if x.completed_at else ""}

def history_rows(db, gym):
    return [view(x) for x in db.scalars(select(DriveSync).where(DriveSync.gym_id == gym.id)
                                        .order_by(DriveSync.day.desc()).limit(60))]

@router.get("/status")
def status(gym=Depends(owner), db=Depends(get_db)):
    c = connection(db, gym)
    is_configured = configured()
    return {"configured": is_configured, "missing_settings": missing_settings(),
            "status": reported_status(db, c, is_configured),
            "email": c.email if c else "", "enabled": bool(c and c.enabled),
            "timezone": c.timezone if c else os.getenv("DEFAULT_GYM_TIMEZONE", "Asia/Kolkata"),
            "report_time": c.report_time if c else os.getenv("REPORT_GENERATION_TIME", "23:59"),
            "sheet_url": c.sheet_url if c else "", "last_sync_at": c.last_sync_at.isoformat() + "Z" if c and c.last_sync_at else "",
            "path": f"GymPilot/{core.folder_name(gym.name)}/yyyy/mm/dd/", "history": history_rows(db, gym)}

@router.get("/connect")
def connect(gym=Depends(owner), db=Depends(get_db)):
    if not configured():
        raise HTTPException(503, "Google Drive is not configured on this server")
    c = connection(db, gym)
    if not c:
        c = DriveConnection(gym_id=gym.id, timezone=os.getenv("DEFAULT_GYM_TIMEZONE", "Asia/Kolkata"),
                            report_time=os.getenv("REPORT_GENERATION_TIME", "23:59"))
        db.add(c)
    c.nonce = secrets.token_urlsafe(16)
    db.commit()
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": os.environ["GOOGLE_CLIENT_ID"], "redirect_uri": os.environ["GOOGLE_REDIRECT_URI"],
        "response_type": "code", "scope": SCOPES, "access_type": "offline", "prompt": "consent",
        "state": core.make_state(SECRET, gym.id, c.nonce)})
    response = JSONResponse({"url": url})
    response.set_cookie("gp_drive", c.nonce, max_age=600, httponly=True, samesite="lax",
                        secure=os.environ["GOOGLE_REDIRECT_URI"].startswith("https"))
    return response

@router.get("/callback")
def callback(request: Request, state: str = "", code: str = "", db=Depends(get_db)):
    done = lambda result: RedirectResponse(f"/integrations?drive={result}")
    try:
        gym_id, nonce = core.read_state(SECRET, state)
        c = db.scalar(select(DriveConnection).where(DriveConnection.gym_id == gym_id))
        # single use, and only in the browser that started the sign-in
        if not c or not code or c.nonce != nonce or request.cookies.get("gp_drive") != nonce:
            return done("failed")
        c.nonce = ""
        db.commit()
        t = token_call(grant_type="authorization_code", code=code, redirect_uri=os.environ["GOOGLE_REDIRECT_URI"])
        if "drive.file" not in t.get("scope", "") or not t.get("refresh_token"):
            return done("permission")
        verify_drive_api(t["access_token"])
        info = core.check(requests.get("https://openidconnect.googleapis.com/v1/userinfo", timeout=20,
                          headers={"Authorization": "Bearer " + t["access_token"]})).json()
        c.email, c.account_id = info.get("email", ""), info.get("sub", "")
        c.access_token = box().encrypt(t["access_token"].encode()).decode()
        c.refresh_token = box().encrypt(t["refresh_token"].encode()).decode()
        c.token_expiry = now() + dt.timedelta(seconds=t.get("expires_in", 3600))
        c.status, c.enabled, c.connected_at = "CONNECTED", True, c.connected_at or now()
        record_audit(db, actor_role="OWNER", gym_id=gym_id, action="DRIVE_CONNECTED", entity="drive", entity_id=c.id)
        db.commit()
        return done("connected")
    except (core.DriveError, requests.RequestException, ValueError, KeyError):
        return done("failed")

@router.post("/disconnect")
def disconnect(gym=Depends(owner), db=Depends(get_db)):
    c = connection(db, gym)
    if c:
        try:
            if c.refresh_token:
                requests.post("https://oauth2.googleapis.com/revoke", timeout=15,
                              data={"token": box().decrypt(c.refresh_token.encode()).decode()})
        except Exception:
            pass  # local credentials are removed regardless
        c.access_token = c.refresh_token = c.nonce = ""
        c.status, c.enabled = "NOT_CONNECTED", False
        record_audit(db, actor_role="OWNER", gym_id=gym.id, action="DRIVE_DISCONNECTED", entity="drive", entity_id=c.id)
        db.commit()
    return {"ok": True}

class Settings(BaseModel):
    enabled: bool
    timezone: str = Field(max_length=64)
    report_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")

@router.put("/settings")
def save(body: Settings, gym=Depends(owner), db=Depends(get_db)):
    c = connection(db, gym)
    if not c:
        raise HTTPException(409, "Connect Google Drive first")
    try:
        ZoneInfo(body.timezone)
    except Exception:
        raise HTTPException(400, "Unknown timezone")
    c.enabled, c.timezone, c.report_time = body.enabled, body.timezone, body.report_time
    db.commit()
    return {"ok": True}

@router.post("/test")
def test(gym=Depends(owner), db=Depends(get_db)):
    c = connection(db, gym)
    try:
        if not c:
            raise core.DriveError("Google Drive is not connected")
        core.check(client(db, c).call("GET", core.FILES, params={"pageSize": 1}))
    except core.DriveError as exc:
        if c and exc.reconnect:
            c.status = "RECONNECT"
            db.commit()
        raise HTTPException(502, str(exc))
    return {"ok": True}

@router.post("/sync")
def sync(date: dt.date | None = None, gym=Depends(owner), db=Depends(get_db)):
    c = connection(db, gym)
    if not c or c.status != "CONNECTED" or not configured():
        raise HTTPException(409, "Connect Google Drive first")
    today = dt.datetime.now(ZoneInfo(c.timezone)).date()
    if date and date > today:
        raise HTTPException(400, "Date is in the future")
    return view(sync_day(db, gym, c, date or today))

@router.get("/sync-history")
@router.get("/reports")
def history(gym=Depends(owner), db=Depends(get_db)):
    return history_rows(db, gym)

@router.get("/reports/{report_id}")
def report(report_id: int, gym=Depends(owner), db=Depends(get_db)):
    x = db.get(DriveSync, report_id)
    if not x or x.gym_id != gym.id:
        raise HTTPException(404, "Report not found")
    return view(x)
