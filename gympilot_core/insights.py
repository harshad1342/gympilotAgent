"""Call script management, the Exotel speech endpoint and the automation overview."""
import datetime as dt
import os
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

import extras
from app import IST, SECRET, owner, throttle, today
from .integrations.exotel import service as exotel
from . import reminders, voice
from .database import get_db, now
from .models import Attendance, DriveConnection, DriveSync, Gym, Job, Member, VoiceTemplate

router = APIRouter()

def script(db, gym_id, purpose, lang):
    """(text, audio_url): the gym's saved script, else the built-in one."""
    row = db.scalar(select(VoiceTemplate).where(VoiceTemplate.gym_id == gym_id, VoiceTemplate.purpose == purpose,
                                                VoiceTemplate.language == lang))
    return (row.text, row.audio_url) if row else (voice.DEFAULTS[lang][purpose], "")

@router.api_route("/voice/speech", methods=["GET", "HEAD"])
def speech(request: Request, db=Depends(get_db)):
    """Dynamic URL for Exotel's Greeting applet: plain text, or an audio file URL."""
    job_id = voice.verify(SECRET, request.query_params.get("CustomField", ""))
    job = db.get(Job, job_id) if job_id else None
    if not job or job.kind != "CALL":
        raise HTTPException(404, "Unknown call")
    member, gym = db.get(Member, job.member_id), db.get(Gym, job.gym_id)
    lang = voice.language(member.language)
    text, audio = script(db, gym.id, voice.template_purpose(job.purpose, member.expiry, today()), lang)
    body = audio or voice.render(text, lang, member.name, gym.name, member.expiry)
    return Response(body.encode(), headers={"content-type": "text/plain"})

class Template(BaseModel):
    purpose: str
    language: str
    text: str = Field(min_length=5, max_length=500)
    audio_url: str = Field(default="", max_length=500)

@router.get("/automation/voice-templates")
def templates(gym=Depends(owner), db=Depends(get_db)):
    out = []
    for lang in voice.LANGUAGES:
        for purpose in voice.PURPOSES:
            text, audio = script(db, gym.id, purpose, lang)
            out.append({"language": lang, "purpose": purpose, "text": text, "audio_url": audio,
                        "preview": voice.render(text, lang, "Rohit", gym.name, today() + dt.timedelta(days=2))})
    return {"templates": out, "members": [
        {"id": m.id, "name": m.name, "language": m.language} for m in
        db.scalars(select(Member).where(Member.gym_id == gym.id).order_by(Member.name))]}

@router.put("/automation/voice-templates")
def save_template(body: Template, gym=Depends(owner), db=Depends(get_db)):
    if body.language not in voice.LANGUAGES or body.purpose not in voice.PURPOSES:
        raise HTTPException(400, "Unknown language or purpose")
    if body.audio_url and not body.audio_url.startswith("https://"):
        raise HTTPException(400, "Audio URL must start with https://")
    row = db.scalar(select(VoiceTemplate).where(VoiceTemplate.gym_id == gym.id, VoiceTemplate.purpose == body.purpose,
                                                VoiceTemplate.language == body.language))
    if not row:
        row = VoiceTemplate(gym_id=gym.id, purpose=body.purpose, language=body.language)
        db.add(row)
    row.text, row.audio_url = body.text.strip(), body.audio_url.strip()
    db.commit()
    return {"ok": True}

class Preference(BaseModel):
    language: str

@router.put("/members/{member_id}/language")
def set_language(member_id: int, body: Preference, gym=Depends(owner), db=Depends(get_db)):
    member = db.get(Member, member_id)
    if not member or member.gym_id != gym.id:
        raise HTTPException(404, "Member not found")
    if body.language and body.language not in voice.LANGUAGES:
        raise HTTPException(400, "Unknown language")
    member.language = body.language
    db.commit()
    return {"ok": True}

@router.get("/automation/dashboard")
def dashboard(start: dt.date | None = None, end: dt.date | None = None, channel: str = "", language: str = "",
              gym=Depends(owner), db=Depends(get_db)):
    now_day = today()
    end = end or now_day
    start = start or end - dt.timedelta(days=6)
    if start > end or (end - start).days > 92:
        raise HTTPException(400, "Choose a range of up to 93 days")
    ist = dt.timedelta(hours=5, minutes=30)  # job times are stored in UTC
    low = dt.datetime.combine(start, dt.time.min) - ist
    high = dt.datetime.combine(end, dt.time.min) + dt.timedelta(days=1) - ist
    members = {m.id: m for m in db.scalars(select(Member).where(Member.gym_id == gym.id))}
    lang_of = {i: voice.language(m.language) for i, m in members.items()}
    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    daily = {str(d): dict.fromkeys(("attendance", "new_members", "expiring", "whatsapp", "calls", "reports"), 0) for d in days}

    def bump(day, key, count=1):
        if str(day) in daily:
            daily[str(day)][key] += count

    totals = dict.fromkeys(("wa_sent", "wa_delivered", "wa_failed", "calls_initiated", "calls_completed", "calls_failed"), 0)
    by_language = dict.fromkeys(voice.LANGUAGES, 0)
    query = select(Job).where(Job.gym_id == gym.id, Job.created >= low, Job.created < high)
    if channel in ("WA", "CALL"):
        query = query.where(Job.kind == channel)
    seconds = []
    for j in db.scalars(query):
        if j.purpose == "TEST":
            continue
        lang = lang_of.get(j.member_id)
        if language and lang != language:
            continue
        sent = j.status == "SENT"
        day = (j.created + ist).date()
        if j.kind == "CALL":
            totals["calls_initiated"] += bool(j.dispatched_at)
            totals["calls_completed"] += sent
            if j.duration and (not language or lang == language):
                seconds.append(j.duration)
            totals["calls_failed"] += j.status == "FAILED"
            bump(day, "calls")
        else:
            totals["wa_sent"] += sent
            totals["wa_delivered"] += j.error in ("delivered", "read")
            totals["wa_failed"] += j.status == "FAILED"
            bump(day, "whatsapp")
        if lang and j.dispatched_at:
            by_language[lang] += 1
    for day, count in db.execute(select(Attendance.day, func.count()).where(
            Attendance.gym_id == gym.id, Attendance.day >= start, Attendance.day <= end).group_by(Attendance.day)):
        bump(day, "attendance", count)
    for m in members.values():
        bump(m.join_date, "new_members")
        bump(m.expiry, "expiring")
    for r in db.scalars(select(DriveSync).where(DriveSync.gym_id == gym.id, DriveSync.day >= start, DriveSync.day <= end)):
        if r.status == "SUCCESS":
            bump(r.day, "reports")
    drive = db.scalar(select(DriveConnection).where(DriveConnection.gym_id == gym.id))
    latest = db.scalar(select(DriveSync).where(DriveSync.gym_id == gym.id).order_by(DriveSync.day.desc()).limit(1))
    for channel_name, done, failed in (("whatsapp", "wa_sent", "wa_failed"), ("call", "calls_completed", "calls_failed")):
        tried = totals[done] + totals[failed]
        totals[channel_name + "_success"] = round(100 * totals[done] / tried) if tried else None
    totals["upcoming_expiry"] = sum(0 <= (m.expiry - now_day).days <= 7 for m in members.values())
    totals["inactive"] = sum(m.expiry >= now_day and (now_day - (m.last_visit or m.join_date)).days >= gym.inactive_days
                             for m in members.values())
    totals["pending_jobs"] = db.scalar(select(func.count()).select_from(Job).where(
        Job.gym_id == gym.id, Job.status.in_(("PENDING", "RETRYING"))))
    totals["call_seconds"] = sum(seconds)
    totals["avg_call_seconds"] = round(sum(seconds) / len(seconds)) if seconds else None

    def recent(*where):
        rows = db.scalars(select(Job).where(Job.gym_id == gym.id, *where).order_by(Job.id.desc()).limit(20))
        return [{"id": j.id, "member": members[j.member_id].name if j.member_id in members else "", "kind": j.kind,
                 "purpose": j.purpose, "status": j.status, "error": j.error, "duration": j.duration,
                 "unknown": j.provider_status == "dispatch_outcome_unknown",
                 "when": j.created.isoformat() + "Z"} for j in rows]

    return {"failed": recent(Job.status == "FAILED", Job.purpose != "TEST"), "calls": recent(Job.kind == "CALL"),
            "start": str(start), "end": str(end), "totals": totals, "daily": daily, "languages": by_language,
            "drive": drive.status if drive else "NOT_CONNECTED",
            "report": f"{latest.day} {latest.status}" if latest else "None yet"}

def blocked(db, gym, member, kind):
    """Why this gym may not contact this member right now, or None."""
    if os.getenv("GLOBAL_PAUSE") == "1" or gym.paused or gym.suspended or not extras.gym_verified(db, gym):
        return "Automation is paused or the gym is not verified"
    if not (gym.call_on if kind == "CALL" else gym.wa_on):
        return "This channel is switched off in Automations"
    if member.opted_out or not (member.consent_call if kind == "CALL" else member.consent_wa):
        return "The member has not consented or has opted out"
    return None

@router.post("/automation/test-call")
def test_call(member_id: int, gym=Depends(owner), db=Depends(get_db)):
    member = db.get(Member, member_id)
    if not member or member.gym_id != gym.id:
        raise HTTPException(404, "Member not found")
    reason = blocked(db, gym, member, "CALL")
    if not reason:
        reason = exotel.not_ready_reason(exotel.settings_for(db, gym.id))
    if reason:
        raise HTTPException(409, reason)
    throttle(f"testcall:{gym.id}")
    # DISPATCHING keeps the worker away; tries=2 means the webhook never re-dials a test
    job = Job(gym_id=gym.id, member_id=member.id, kind="CALL", purpose="TEST", ref="", text="Test call",
              key=f"TEST:{uuid.uuid4().hex}", status="DISPATCHING", tries=2,
              provider="exotel-dispatching", dispatch_started_at=now())
    db.add(job)
    db.commit()
    try:
        result = exotel.dispatch(db, gym, member, job, SECRET)
    except Exception as exc:
        known = isinstance(exc, (exotel.CallBlocked, exotel.client.ExotelError))
        job.status, job.provider, job.error = "FAILED", "", str(exc)[:200] if known else "Call failed"
        db.commit()
        raise HTTPException(409 if isinstance(exc, exotel.CallBlocked) else 502, job.error)
    job.status, job.provider = "DISPATCHED", "exotel:" + result.sid
    job.provider_status, job.dispatched_at = result.status, now()
    db.commit()
    return {"message": "Calling " + member.name}

@router.post("/automation/jobs/{job_id}/retry")
def retry_job(job_id: int, confirm: bool = False, gym=Depends(owner), db=Depends(get_db)):
    job = db.get(Job, job_id)
    if not job or job.gym_id != gym.id:
        raise HTTPException(404, "Job not found")
    if job.status != "FAILED" or job.purpose == "TEST":
        raise HTTPException(409, "Only failed automation jobs can be retried")
    if job.provider_status == "dispatch_outcome_unknown" and not confirm:
        raise HTTPException(409, "The call may already have happened. Confirm to retry.")
    member = db.get(Member, job.member_id)
    reason = blocked(db, gym, member, job.kind)
    if not reason and reminders.job_is_stale(job.purpose, job.ref, member.expiry,
                                             member.last_visit or member.join_date, today()):
        reason = "This reminder no longer applies (renewed, expired or visited)"
    if reason:
        raise HTTPException(409, reason)
    done = db.execute(update(Job).where(Job.id == job.id, Job.status == "FAILED").values(
        status="PENDING", tries=0, error="", provider="", provider_status="", duration=None,
        dispatched_at=None, run_at=now())).rowcount
    db.commit()
    return {"queued": bool(done)}
