"""All calling goes through here. The gym always comes from the job or the signed-in owner."""
import datetime as dt
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from ... import voice
from ...database import now
from ...models import ExotelCallAttempt, ExotelSettings, Notif
from . import client, credentials


class CallBlocked(Exception):
    """The call must not be made. retry_later=True keeps the job queued."""

    def __init__(self, reason, retry_later=False):
        super().__init__(reason)
        self.retry_later = retry_later


@dataclass(frozen=True)
class CallResult:
    sid: str
    status: str


def settings_for(db, gym_id):
    return db.scalar(select(ExotelSettings).where(ExotelSettings.gym_id == gym_id))


def max_retries(db, gym_id):
    s = settings_for(db, gym_id)
    return s.max_retries if s else 0


def flows(s):
    try:
        return json.loads(s.flow_configuration or "{}")
    except ValueError:
        return {}


def not_ready_reason(s):
    if not s:
        return "Exotel setup is required"
    if not s.is_enabled:
        return "Automated calling is disabled"
    if s.connection_status == "INVALID":
        return "Exotel credentials are invalid; update them"
    if s.connection_status != "CONNECTED":
        return "Exotel connection has not been verified"
    if not (s.caller_id and flows(s)):
        return "Exotel caller ID or flow app ID is missing"
    return None


def alert_owner(db, gym_id, text):
    """At most one identical alert per day."""
    since = now() - dt.timedelta(hours=24)
    if not db.scalar(select(Notif.id).where(Notif.gym_id == gym_id, Notif.text == text[:200], Notif.created >= since)):
        db.add(Notif(gym_id=gym_id, text=text[:200], kind="ALERT"))


def callback_token(job_id, issued_at=None):
    """Exotel does not sign callbacks, so each call gets its own expiring HMAC URL token."""
    secret = os.getenv("EXOTEL_WEBHOOK_SECRET", "")
    if not secret:
        raise CallBlocked("Exotel callback secret is not configured on the server", retry_later=True)
    issued_at = issued_at or int(time.time())
    signature = hmac.new(secret.encode(), f"gympilot:call:{job_id}:{issued_at}".encode(), hashlib.sha256).hexdigest()
    return f"{job_id}.{issued_at}.{signature}"


def valid_callback_token(token, job_id, at=None):
    if not os.getenv("EXOTEL_WEBHOOK_SECRET", ""):
        return False
    try:
        token_job, issued_text, signature = token.split(".", 2)
        issued_at = int(issued_text)
    except (AttributeError, TypeError, ValueError):
        return False
    at = at or int(time.time())
    if token_job != str(job_id) or issued_at > at + 60 or at - issued_at > 30 * 24 * 3600:
        return False
    expected = callback_token(job_id, issued_at).rsplit(".", 1)[1]
    return hmac.compare_digest(signature.encode(), expected.encode())


def check_allowed(db, gym, member, job, at=None):
    """Every rule, re-checked immediately before dialling. Returns the gym's settings."""
    s = settings_for(db, gym.id)
    reason = not_ready_reason(s)
    if reason:
        raise CallBlocked(reason)
    if member.gym_id != gym.id or job.gym_id != gym.id or job.member_id != member.id:
        raise CallBlocked("Member does not belong to this gym")
    if member.opted_out or not member.consent_call:
        raise CallBlocked("Member has opted out or not consented")
    if not gym.call_on:
        raise CallBlocked("Calls are switched off in Automations")
    if not (member.phone.isdigit() and 10 <= len(member.phone) <= 15):
        raise CallBlocked("Member phone number is not valid")
    zone = ZoneInfo(s.timezone)
    local = (at or now()).replace(tzinfo=dt.timezone.utc).astimezone(zone)
    if not s.call_start_hour <= local.hour < s.call_end_hour:
        raise CallBlocked("Outside calling hours", retry_later=True)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    start = start.astimezone(dt.timezone.utc).replace(tzinfo=None)
    attempts = select(func.count()).select_from(ExotelCallAttempt).where(
        ExotelCallAttempt.gym_id == gym.id, ExotelCallAttempt.started_at >= start)
    if db.scalar(attempts.where(ExotelCallAttempt.member_id == member.id)) >= s.max_calls_per_member_per_day:
        raise CallBlocked("Daily call limit for this member reached", retry_later=True)
    if db.scalar(attempts) >= gym.call_limit:
        raise CallBlocked("Daily call limit for the gym reached", retry_later=True)
    return s


def dispatch(db, gym, member, job, secret, at=None):
    """Place one call on this gym's own account and record the attempt.

    Raises CallBlocked (nothing dialled) or client.ExotelError (see .kind).
    """
    s = check_allowed(db, gym, member, job, at)
    public_url = os.getenv("PUBLIC_URL", "").rstrip("/")
    if urlsplit(public_url).scheme != "https" or not urlsplit(public_url).netloc:
        raise CallBlocked("Exotel requires a public HTTPS callback URL (PUBLIC_URL)", retry_later=True)
    try:
        key = credentials.decrypt(s.encrypted_api_key)
        token = credentials.decrypt(s.encrypted_api_token)
    except credentials.CredentialError as exc:
        raise CallBlocked(str(exc)) from None
    apps = flows(s)
    preferred = member.language if member.language in voice.LANGUAGES else s.default_language
    language = next((x for x in (preferred, s.default_language) if x in apps), next(iter(apps)))
    callback = f"{public_url}/api/webhooks/call?{urlencode({'token': callback_token(job.id)})}"
    attempt = ExotelCallAttempt(gym_id=gym.id, job_id=job.id, member_id=member.id, language=language,
                                status="submitting", started_at=at or now(), retry_number=job.tries)
    db.add(attempt)
    db.commit()  # recorded before dialling, so a crash can never hide a call from the daily limit
    try:
        sid, status = client.connect_to_flow(s.region, s.exotel_sid, key, token, {
            "From": member.phone,
            "CallerId": s.caller_id,
            "Url": f"http://my.exotel.com/{s.exotel_sid}/exoml/start_voice/{apps[language]}",
            "CustomField": voice.sign(secret, job.id),
            "StatusCallback": callback,
            "StatusCallbackEvents": "terminal",
            "StatusCallbackContentType": "application/json",
        })
    except client.ExotelError as exc:
        attempt.status = "outcome_unknown" if exc.kind == "unknown" else "dispatch_failed"
        attempt.error = str(exc)[:200]
        if exc.kind == "auth":
            s.connection_status, s.status_detail = "INVALID", str(exc)[:200]
            alert_owner(db, gym.id, "Exotel rejected your credentials. Calls are paused until you update them.")
        db.commit()
        raise
    attempt.sid, attempt.status = sid, status[:80]
    db.commit()
    return CallResult(sid, status)
