"""Exotel terminal-status callbacks. Idempotent; a token only ever matches its own call."""
import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, update

from ...database import get_db, now
from ...models import ExotelCallAttempt, Job
from . import service

router = APIRouter()
IN_PROGRESS = {"initiated", "queued", "ringing", "answered", "in-progress", "in_progress"}
SUCCESS = {"completed"}
FAILED = {"failed", "busy", "no-answer", "canceled", "cancelled"}


@router.post("/webhooks/call")
async def call_hook(req: Request, db=Depends(get_db)):
    content_type = req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    try:
        if content_type == "application/json":
            payload = await req.json()
            if not isinstance(payload, dict):
                raise HTTPException(400, "Invalid callback payload")
        elif content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
            payload = dict((await req.form()).items())
        else:
            raise HTTPException(415, "Unsupported callback content type")
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid callback payload") from None
    fields = {str(k).casefold(): v for k, v in payload.items()}
    sid = str(fields.get("callsid", "")).strip()
    status = str(fields.get("status", "")).strip().casefold()
    if not sid or not status:
        raise HTTPException(400, "CallSid and Status are required")
    token = req.query_params.get("token", "")
    try:
        job_id = int(token.split(".", 1)[0])
    except ValueError:
        raise HTTPException(403, "Invalid callback token") from None
    if not service.valid_callback_token(token, job_id):
        raise HTTPException(403, "Invalid callback token")
    job = db.get(Job, job_id)
    if not job or job.kind != "CALL" or job.provider != "exotel:" + sid:
        raise HTTPException(404, "Call SID not found")
    if job.status != "DISPATCHED":
        return {"ok": True, "duplicate": True, "status": job.status}
    if status not in IN_PROGRESS | SUCCESS | FAILED:
        job.provider_status = status[:80]
        db.commit()
        return {"ok": True, "ignored": True, "status": status}

    seconds = str(fields.get("conversationduration") or "")
    duration = min(int(seconds), 86400) if seconds.isdigit() and status not in IN_PROGRESS else None
    values = {"provider_status": status}
    retry_allowed = job.tries < service.max_retries(db, job.gym_id)
    if status in SUCCESS:
        values.update(status="SENT", error="")
    elif status in FAILED:
        values["error"] = f"Exotel call {status}"
        if retry_allowed:
            values.update(status="RETRYING", tries=job.tries + 1, run_at=now() + dt.timedelta(hours=1))
        else:
            values["status"] = "FAILED"
    if duration is not None:
        values["duration"] = duration
    # Compare-and-set so two concurrent deliveries cannot both schedule a retry.
    changed = db.execute(update(Job).where(Job.id == job.id, Job.status == "DISPATCHED").values(**values)).rowcount
    if not changed:
        db.rollback()
        return {"ok": True, "duplicate": True, "status": job.status}
    attempt = db.scalar(select(ExotelCallAttempt).where(
        ExotelCallAttempt.gym_id == job.gym_id, ExotelCallAttempt.job_id == job.id, ExotelCallAttempt.sid == sid))
    if attempt:
        attempt.status = status
        attempt.duration = duration
        attempt.error = values.get("error", "")
        if status not in IN_PROGRESS:
            attempt.completed_at = now()
    if values.get("status") == "FAILED":
        service.alert_owner(db, job.gym_id, f"Call failed ({status})")
    db.commit()
    db.refresh(job)
    return {"ok": True, "status": job.status}
