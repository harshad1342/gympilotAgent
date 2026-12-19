"""Owner settings, connection test and call history. Staff are denied by the `owner` dependency."""
import datetime as dt
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select

from app import IST, cur, date_range, master, mask, owner, throttle, today
from ...audit import record_audit
from ...database import get_db, now
from ...models import ExotelCallAttempt, ExotelSettings, Gym, Job, Member
from . import client, credentials, service
from .schemas import ExotelCredentialsInput, ExotelSettingsInput

router = APIRouter()


def view(s):
    """Public shape. Secrets are never decrypted or returned."""
    if not s:
        return {"configured": False, "status": "Not Configured", "is_enabled": False, "has_credentials": False}
    status = {"CONNECTED": "Connected", "INVALID": "Invalid Credentials", "ERROR": "Connection Error"}.get(
        s.connection_status, "Not Configured")
    if not s.is_enabled and s.connection_status == "CONNECTED":
        status = "Disabled"
    return {
        "configured": True, "status": status, "detail": s.status_detail, "is_enabled": s.is_enabled,
        "has_credentials": bool(s.encrypted_api_token), "api_key": "••••••••", "api_token": "••••••••",
        "exotel_sid": s.exotel_sid, "caller_id": s.caller_id, "region": s.region,
        "flow_apps": service.flows(s), "default_language": s.default_language,
        "call_start_hour": s.call_start_hour, "call_end_hour": s.call_end_hour, "timezone": s.timezone,
        "max_calls_per_member_per_day": s.max_calls_per_member_per_day, "max_retries": s.max_retries,
        "last_tested_at": s.last_tested_at.isoformat() + "Z" if s.last_tested_at else None,
    }


def resolve(s, body):
    """Merge submitted credentials with saved ones for this gym only."""
    try:
        key = body.api_key.strip() or (credentials.decrypt(s.encrypted_api_key) if s else "")
        token = body.api_token.strip() or (credentials.decrypt(s.encrypted_api_token) if s else "")
    except credentials.CredentialError as exc:
        raise HTTPException(400, str(exc)) from None
    sid = body.exotel_sid.strip() or (s.exotel_sid if s else "")
    if not (sid and key and token):
        raise HTTPException(400, "Enter the account SID, API key and API token")
    return sid, key, token


@router.get("/exotel")
def get_settings(gym=Depends(owner), db=Depends(get_db)):
    return view(service.settings_for(db, gym.id))


@router.put("/exotel")
def save_settings(body: ExotelSettingsInput, gym=Depends(owner), user=Depends(cur), db=Depends(get_db)):
    """Validate with Exotel first; nothing is stored if validation fails."""
    throttle(f"exotel:{gym.id}")
    s = service.settings_for(db, gym.id)
    sid, key, token = resolve(s, body)
    if body.is_enabled and not (body.caller_id and body.flow_apps):
        raise HTTPException(400, "Caller ID and at least one flow app ID are needed to enable calling")
    if db.scalar(select(ExotelSettings.id).where(ExotelSettings.exotel_sid == sid, ExotelSettings.gym_id != gym.id)):
        raise HTTPException(409, "This Exotel account cannot be linked. Each gym needs its own account.")
    try:
        sealed_key, sealed_token = credentials.encrypt(key), credentials.encrypt(token)
    except credentials.CredentialError as exc:
        raise HTTPException(503, str(exc)) from None
    try:
        client.check_account(body.region, sid, key, token)
    except client.ExotelError as exc:
        raise HTTPException(502 if exc.kind == "unreachable" else 400, str(exc)) from None
    rotated = bool(s and (body.api_key or body.api_token))
    if not s:
        s = ExotelSettings(gym_id=gym.id)
        db.add(s)
    s.exotel_sid, s.encrypted_api_key, s.encrypted_api_token = sid, sealed_key, sealed_token
    for name in ("is_enabled", "caller_id", "region", "default_language", "call_start_hour", "call_end_hour",
                 "timezone", "max_calls_per_member_per_day", "max_retries"):
        setattr(s, name, getattr(body, name))
    s.flow_configuration = json.dumps(body.flow_apps)
    s.connection_status, s.status_detail, s.last_tested_at = "CONNECTED", "", now()
    record_audit(db, actor=user, gym_id=gym.id, action="EXOTEL_SETTINGS_SAVED", entity="exotel", entity_id=gym.id,
                 after={"enabled": s.is_enabled, "region": s.region, "credentials_rotated": rotated})
    db.commit()
    return view(s)


@router.post("/exotel/test")
def test_connection(body: ExotelCredentialsInput, gym=Depends(owner), db=Depends(get_db)):
    throttle(f"exotel:{gym.id}")
    s = service.settings_for(db, gym.id)
    unsaved = bool(body.api_key or body.api_token or (body.exotel_sid and (not s or body.exotel_sid != s.exotel_sid))
                   or (s and body.region != s.region))
    sid, key, token = resolve(s, body)
    status, message = "CONNECTED", "Connection successful. Caller ID and flow are verified by a test call."
    try:
        client.check_account(body.region, sid, key, token)
    except client.ExotelError as exc:
        status, message = ("INVALID" if exc.kind == "auth" else "ERROR"), str(exc)
    if s and not unsaved:  # only a test of the saved values changes the saved status
        s.connection_status, s.status_detail, s.last_tested_at = status, "" if status == "CONNECTED" else message, now()
        db.commit()
    return {"ok": status == "CONNECTED", "status": status, "message": message, "saved": bool(s) and not unsaved}


@router.delete("/exotel")
def remove_settings(gym=Depends(owner), user=Depends(cur), db=Depends(get_db)):
    s = service.settings_for(db, gym.id)
    if s:
        db.delete(s)
        record_audit(db, actor=user, gym_id=gym.id, action="EXOTEL_SETTINGS_REMOVED", entity="exotel",
                     entity_id=gym.id)
        db.commit()
    return {"ok": True}


@router.get("/exotel/calls")
def call_history(start_date: dt.date | None = None, end_date: dt.date | None = None, member: str = "",
                 status: str = "", purpose: str = "", gym=Depends(owner), db=Depends(get_db)):
    end = end_date or today()
    start, end = date_range(start_date or end - dt.timedelta(days=29), end)
    where = [ExotelCallAttempt.gym_id == gym.id,
             ExotelCallAttempt.started_at >= dt.datetime.combine(start, dt.time.min) - IST,
             ExotelCallAttempt.started_at < dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min) - IST]
    if member.strip():
        where.append(Member.name.ilike(f"%{member.strip()}%"))
    if status.strip():
        where.append(ExotelCallAttempt.status == status.strip())
    if purpose.strip():
        where.append(Job.purpose.startswith(purpose.strip()))
    base = (select(ExotelCallAttempt, Member, Job)
            .join(Member, (Member.id == ExotelCallAttempt.member_id) & (Member.gym_id == gym.id))
            .join(Job, (Job.id == ExotelCallAttempt.job_id) & (Job.gym_id == gym.id))
            .where(*where))
    total, seconds = db.execute(base.with_only_columns(
        func.count(ExotelCallAttempt.id), func.coalesce(func.sum(ExotelCallAttempt.duration), 0))).one()
    rows = db.execute(base.order_by(ExotelCallAttempt.id.desc()).limit(200))
    return {
        "usage": {"calls": total, "seconds": seconds,
                  "note": "Informational only. Exotel bills your account directly."},
        "calls": [{
            "member": m.name, "phone": mask(m.phone), "purpose": j.purpose,
            "when": a.started_at.isoformat() + "Z", "status": a.status, "duration": a.duration,
            "language": a.language, "retry": max(0, a.retry_number), "error": a.error, "reference": a.sid,
        } for a, m, j in rows],
    }


@router.get("/admin/integrations")
def integration_health(_=Depends(master), db=Depends(get_db)):
    """Diagnostics for the platform team: no SIDs, numbers or secrets."""
    rows = db.execute(select(Gym.id, Gym.name, ExotelSettings).outerjoin(
        ExotelSettings, ExotelSettings.gym_id == Gym.id).order_by(Gym.id))
    return [{"gym_id": i, "gym": name, "exotel_status": view(s)["status"],
             "exotel_enabled": bool(s and s.is_enabled)} for i, name, s in rows]
