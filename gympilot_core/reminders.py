"""Reminder rules and message wording for the retention / renewal agent.

Kept free of database and web imports so every rule can be unit tested.

Rules (all times are Asia/Kolkata):
  * Membership expiry reminders go out ``EXPIRY_REMIND_DAYS`` days before the expiry
    date (default "4,3,2,1": four, three, two and one day before). Nothing is sent
    after expiry.
  * A WhatsApp message and a call are queued when an active member has not visited for
    ``Gym.inactive_days`` days (default 7).  A softer WhatsApp-only nudge follows at
    twice that number of days.
  * Expiry reminders are WhatsApp-only unless a day is listed in ``EXPIRY_CALL_DAYS``.

The WhatsApp template is ``Hi {{1}}, message from {{2}}: {{3}}`` so the texts below
start lower-case, contain no greeting, and never contain a newline.
"""

import os

DEFAULT_EXPIRY_DAYS = "4,3,2,1"
DEFAULT_EXPIRY_CALL_DAYS = "1"
STOP_HINT = "Reply STOP to opt out."


def _day_list(env_name, default):
    raw = os.environ.get(env_name)
    if raw is None:
        raw = default
    days = set()
    for part in str(raw).split(","):
        part = part.strip()
        if part.isdigit() and int(part) >= 0:  # 0 = expiry day; negatives are ignored
            days.add(int(part))
    return sorted(days, reverse=True)


def expiry_days():
    """Days-before-expiry on which a reminder is queued, e.g. [4, 3, 2, 1]."""
    return _day_list("EXPIRY_REMIND_DAYS", DEFAULT_EXPIRY_DAYS)


def expiry_call_days():
    """Subset of reminder days that also trigger a call (default: one day before)."""
    allowed = set(expiry_days())
    return [d for d in _day_list("EXPIRY_CALL_DAYS", DEFAULT_EXPIRY_CALL_DAYS) if d in allowed]


def expiry_text(days_left, expiry_date):
    if days_left == 0:
        when = f"today ({expiry_date})"
    elif days_left == 1:
        when = f"tomorrow ({expiry_date})"
    else:
        when = f"in {days_left} days on {expiry_date}"
    return (
        f"your membership expires {when}. Renew now to keep training without a break - "
        f"pay at the front desk or reply RENEW and we will help you. {STOP_HINT}"
    )


def inactive_text(days_absent, will_call):
    text = (
        f"we have not seen you at the gym for {days_absent} days. Is everything okay? "
        "Your goals are waiting - come in for a workout this week! "
        "If something is holding you back (time, health, timings), just reply and we will help."
    )
    if will_call:
        text += " Our team may also give you a quick call."
    return f"{text} {STOP_HINT}"


def inactive_followup_text(days_absent, expiry_date):
    return (
        f"it has been {days_absent} days since your last workout and your membership runs till "
        f"{expiry_date}. Do not let it go to waste - reply here if you want to change your "
        f"timings or pause, and we will sort it out. {STOP_HINT}"
    )


def inactivity_stage(days_absent, inactive_days):
    """Return "INACT", "INACT2" or None for the number of days a member has been absent.

    Each stage only fires inside its own window.  That keeps a freshly connected gym with
    hundreds of long-dormant members from being messaged all at once, and stops a
    member who has been away for 40 days getting two nudges on the same morning.
    """
    n = max(1, int(inactive_days))
    if n <= days_absent < 2 * n:
        return "INACT"
    if 2 * n <= days_absent < 3 * n:
        return "INACT2"
    return None


def plan_for_member(today, expiry, last_visit_or_join, inactive_days, consent_wa, consent_call, wa_on, call_on):
    """Pure decision function: which reminders should exist for a member today?

    Returns a list of ``(purpose, ref, text, kinds)`` tuples; ``kinds`` is a tuple of
    "WA" / "CALL".  ``ref`` is the idempotency reference stored on the job: for expiry
    reminders it contains the expiry date *and* the days left so each reminder day gets
    its own job.  Expired members get nothing.
    """
    left = (expiry - today).days
    if left < 0:
        return []
    plans = []
    if left in expiry_days():
        kinds = ("WA", "CALL") if left in expiry_call_days() else ("WA",)
        plans.append(("EXP", f"{expiry}|{left}", expiry_text(left, expiry), kinds))
    absent = (today - last_visit_or_join).days
    stage = inactivity_stage(absent, inactive_days)
    if stage == "INACT":
        will_call = bool(consent_call and call_on)
        plans.append(("INACT", str(last_visit_or_join), inactive_text(absent, will_call), ("WA", "CALL")))
    elif stage == "INACT2":
        plans.append(("INACT2", str(last_visit_or_join), inactive_followup_text(absent, expiry), ("WA",)))
    return plans


def job_is_stale(purpose, ref, expiry, last_visit_or_join, today):
    """True when a queued job must no longer be sent (renewed, visited, or expired)."""
    if purpose == "EXP":
        return str(expiry) != ref.split("|", 1)[0] or expiry < today
    if purpose in ("INACT", "INACT2"):
        return str(last_visit_or_join) != ref or expiry < today
    return False


def classify_reply(text):
    """Classify an inbound WhatsApp reply: "STOP", "RENEW" or "REPLY"."""
    words = (text or "").strip().upper().replace(".", " ").replace("!", " ").split()
    first = words[0] if words else ""
    if first in {"STOP", "UNSUBSCRIBE", "OPTOUT", "QUIT"} or (len(words) <= 3 and "STOP" in words):
        return "STOP"
    if first in {"RENEW", "RENEWAL", "PAY"} or "RENEW" in words:
        return "RENEW"
    return "REPLY"


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def short_date(day):
    return f"{day.day} {MONTHS[day.month - 1]}"


def reminder_params(name, plan, expiry, today, amount, gym_name):
    """Variables {{1}}..{{5}} of the ``membership_reminder`` template."""
    when = "aaj" if expiry == today else f"{short_date(expiry)} ko"
    return [(name.split() or ["Member"])[0], plan, when, str(amount), gym_name]
