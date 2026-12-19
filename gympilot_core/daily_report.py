"""Nightly (9 PM IST by default) owner report: build, render, and deliver exactly once per gym per day.

"""

import datetime as dt
import html
import os

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import reminders
from .models import Attendance, DailyReport, Gym, Job, Member, OwnerWaReport, Payment, User

IST = dt.timedelta(hours=5.5)
RETRY_AFTER = dt.timedelta(minutes=10)
MAX_ATTEMPTS = 3


def utcnow():
    return dt.datetime.utcnow()


def ist_now():
    return utcnow() + IST


def mask_phone(phone):
    return phone[:2] + "******" + phone[-2:] if len(phone) > 6 else phone


def report_hour():
    try:
        return min(23, max(0, int(os.getenv("REPORT_HOUR", "21"))))
    except ValueError:
        return 21




def day_bounds(day):
    start = dt.datetime.combine(day, dt.time.min) - IST  # naive UTC
    return start, start + dt.timedelta(days=1)


def owner_email(db, gym):
    """Return (email, source): the gym's own address, never a platform-wide one.

    Order: the e-mail the owner chose in Settings, else the e-mail the owner registered with.
    """
    if (gym.report_email or "").strip():
        return gym.report_email.strip(), "gym setting"
    email = db.scalar(
        select(User.email).where(User.gym_id == gym.id, User.role == "OWNER").order_by(User.id)
    )
    return (email or ""), "owner login email"


def build_report(db, gym, day):
    members = list(db.scalars(select(Member).where(Member.gym_id == gym.id)))
    max_remind = max(reminders.expiry_days() or [2])
    active = [m for m in members if m.expiry >= day]
    start, end = day_bounds(day)

    def count_attendance(d):
        return db.scalar(
            select(func.count()).select_from(Attendance).where(Attendance.gym_id == gym.id, Attendance.day == d)
        ) or 0

    pays = list(db.scalars(select(Payment).where(Payment.gym_id == gym.id, Payment.paid_on == day)))
    month_start = day.replace(day=1)
    month_revenue = db.scalar(
        select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.gym_id == gym.id, Payment.paid_on >= month_start, Payment.paid_on <= day
        )
    ) or 0

    expiring = sorted(
        ((m, (m.expiry - day).days) for m in active if 0 <= (m.expiry - day).days <= max_remind),
        key=lambda x: (x[1], x[0].name.lower()),
    )
    recently_expired = sorted(
        ((m, (day - m.expiry).days) for m in members if 1 <= (day - m.expiry).days <= 7),
        key=lambda x: x[1],
    )
    absent = sorted(
        (
            (m, (day - (m.last_visit or m.join_date)).days)
            for m in active
            if (day - (m.last_visit or m.join_date)).days >= gym.inactive_days
        ),
        key=lambda x: -x[1],
    )

    jobs = list(
        db.execute(
            select(Job, Member.name)
            .join(Member, Member.id == Job.member_id)
            .where(Job.gym_id == gym.id, Job.created >= start, Job.created < end)
            .order_by(Job.id)
        )
    )

    def jcount(kind, statuses):
        return sum(1 for j, _ in jobs if j.kind == kind and j.status in statuses)

    delivered = ("SENT", "DISPATCHED")
    responded = [
        (m, m.last_response_at, m.last_response_text)
        for m in members
        if m.last_response_at and start <= m.last_response_at < end
    ]
    failed = [(name, j.kind, j.purpose, j.error or j.provider_status) for j, name in jobs if j.status == "FAILED"]

    def row(m, extra):
        # masked like the Members list: the report travels by e-mail, so full numbers stay in the app
        return {"name": m.name, "phone": mask_phone(m.phone), "plan": m.plan, "expiry": str(m.expiry), **extra}

    return {
        "gym": gym.name,
        "public_id": gym.public_id,
        "date": str(day),
        "checkins": count_attendance(day),
        "checkins_yesterday": count_attendance(day - dt.timedelta(days=1)),
        "new_members": sum(1 for m in members if m.join_date == day),
        "payments_count": len(pays),
        "collection": sum(p.amount for p in pays),
        "month_revenue": month_revenue,
        "total_members": len(members),
        "active": len(active),
        "expired": len(members) - len(active),
        "expiring": [row(m, {"days_left": left}) for m, left in expiring],
        "recently_expired": [row(m, {"days_ago": ago}) for m, ago in recently_expired],
        "absent_total": len(absent),
        "absent": [row(m, {"days_absent": d}) for m, d in absent[:15]],
        "messages": {
            "wa_sent": jcount("WA", delivered),
            "wa_pending": jcount("WA", ("PENDING", "RETRYING", "DISPATCHING")),
            "wa_failed": jcount("WA", ("FAILED",)),
            "calls_done": jcount("CALL", delivered),
            "calls_pending": jcount("CALL", ("PENDING", "RETRYING", "DISPATCHING")),
            "calls_failed": jcount("CALL", ("FAILED",)),
            "skipped": sum(1 for j, _ in jobs if j.status == "SKIPPED"),
        },
        "responses": [
            {"name": m.name, "phone": mask_phone(m.phone), "text": text or "", "at": (at + IST).strftime("%H:%M")}
            for m, at, text in responded
        ],
        "failed": [{"member": n, "kind": k, "purpose": p, "error": e} for n, k, p, e in failed[:10]],
        "inactive_days": gym.inactive_days,
        "remind_days": reminders.expiry_days(),
    }


def _delta(now_value, before):
    diff = now_value - before
    return f"{diff:+d} vs yesterday" if diff else "same as yesterday"


def render_text(r):
    lines = [
        f"{r['gym']} - daily report for {r['date']}",
        "=" * 48,
        f"Check-ins today : {r['checkins']} ({_delta(r['checkins'], r['checkins_yesterday'])})",
        f"New members     : {r['new_members']}",
        f"Collection today: Rs {r['collection']} from {r['payments_count']} payment(s)",
        f"Month to date   : Rs {r['month_revenue']}",
        f"Members         : {r['active']} active, {r['expired']} expired, {r['total_members']} total",
        "",
    ]
    lines.append(f"EXPIRING in the next {max(r['remind_days'] or [2])} days ({len(r['expiring'])}):")
    lines += [
        f"  - {x['name']} ({x['phone']}) - {'today' if x['days_left'] == 0 else str(x['days_left']) + ' day(s)'} left, {x['plan']}"
        for x in r["expiring"]
    ] or ["  none"]
    lines.append(f"\nEXPIRED in the last 7 days, not renewed ({len(r['recently_expired'])}):")
    lines += [f"  - {x['name']} ({x['phone']}) - expired {x['days_ago']} day(s) ago" for x in r["recently_expired"]] or ["  none"]
    lines.append(f"\nNOT VISITED for {r['inactive_days']}+ days ({r['absent_total']}):")
    lines += [f"  - {x['name']} ({x['phone']}) - {x['days_absent']} days" for x in r["absent"]] or ["  none"]
    if r["absent_total"] > len(r["absent"]):
        lines.append(f"  ... and {r['absent_total'] - len(r['absent'])} more (see Members)")
    m = r["messages"]
    lines += [
        "",
        "AGENT ACTIVITY today:",
        f"  WhatsApp: {m['wa_sent']} sent, {m['wa_pending']} waiting, {m['wa_failed']} failed",
        f"  Calls   : {m['calls_done']} placed, {m['calls_pending']} waiting, {m['calls_failed']} failed",
        f"  Skipped : {m['skipped']} (member renewed / visited / replied / opted out)",
        "",
        f"MEMBER REPLIES today ({len(r['responses'])}):",
    ]
    lines += [f"  - {x['at']} {x['name']} ({x['phone']}): {x['text']}" for x in r["responses"]] or ["  none"]
    if r["failed"]:
        lines += ["", "NEEDS ATTENTION - failed messages/calls:"]
        lines += [f"  - {x['member']}: {x['kind']} {x['purpose']} - {x['error']}" for x in r["failed"]]
    lines += ["", "Sent automatically by GymPilot."]
    return "\n".join(lines)


def render_html(r):
    e = html.escape
    m = r["messages"]

    def stat(label, value, sub=""):
        return (
            '<td style="padding:6px"><div style="background:#16181d;border:1px solid #2a2e36;border-radius:10px;padding:14px 12px">'
            f'<div style="font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:#8b93a1">{e(label)}</div>'
            f'<div style="font-size:26px;font-weight:800;color:#ff5a1f;line-height:1.2">{e(str(value))}</div>'
            f'<div style="font-size:11px;color:#8b93a1">{e(sub)}</div></div></td>'
        )

    def section(title, rows, empty="Nothing today"):
        body = "".join(
            f'<tr><td style="padding:7px 0;border-bottom:1px solid #eceff3;font-size:14px;color:#1b1f27">{x}</td></tr>' for x in rows
        ) or f'<tr><td style="padding:7px 0;color:#8b93a1;font-size:14px">{e(empty)}</td></tr>'
        return (
            f'<h3 style="margin:26px 0 6px;font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#ff5a1f">{e(title)}</h3>'
            f'<table width="100%" cellpadding="0" cellspacing="0">{body}</table>'
        )

    def person(x, tail):
        return f"<strong>{e(x['name'])}</strong> &middot; {e(x['phone'])} &middot; <span style=\"color:#5b6472\">{e(tail)}</span>"

    exp_rows = [person(x, "expires today" if x["days_left"] == 0 else f"{x['days_left']} day(s) left") for x in r["expiring"]]
    gone_rows = [person(x, f"expired {x['days_ago']} day(s) ago") for x in r["recently_expired"]]
    abs_rows = [person(x, f"{x['days_absent']} days away") for x in r["absent"]]
    if r["absent_total"] > len(r["absent"]):
        abs_rows.append(f"+ {r['absent_total'] - len(r['absent'])} more in Members")
    rep_rows = [f"<strong>{e(x['name'])}</strong> &middot; {e(x['at'])} &middot; &ldquo;{e(x['text'])}&rdquo;" for x in r["responses"]]
    fail_rows = [f"{e(x['member'])}: {e(x['kind'])} {e(x['purpose'])} - {e(x['error'])}" for x in r["failed"]]
    delta = _delta(r["checkins"], r["checkins_yesterday"])
    return f"""<!doctype html><html><body style="margin:0;background:#f3f4f7;font-family:Segoe UI,Roboto,Helvetica,Arial,sans-serif">
<table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:20px 10px">
<table width="640" cellpadding="0" cellspacing="0" style="max-width:640px;background:#ffffff;border-radius:14px;overflow:hidden">
<tr><td style="background:#0e0f12;padding:26px 28px;border-bottom:4px solid #ffffff">
<div style="font-size:12px;letter-spacing:.2em;color:#ff5a1f;font-weight:700">GYMPILOT &middot; DAILY REPORT</div>
<div style="font-size:26px;font-weight:800;color:#ffffff;margin-top:6px">{e(r['gym'])}</div>
<div style="font-size:13px;color:#8b93a1;margin-top:2px">{e(r['date'])} &middot; nightly summary</div></td></tr>
<tr><td style="padding:14px 22px 0;background:#0e0f12"><table width="100%" cellpadding="0" cellspacing="0"><tr>
{stat('Check-ins', r['checkins'], delta)}{stat('New members', r['new_members'])}{stat('Collected', 'Rs ' + str(r['collection']), str(r['payments_count']) + ' payment(s)')}
</tr><tr>{stat('Active', r['active'], str(r['total_members']) + ' total')}{stat('Expired', r['expired'])}{stat('Month', 'Rs ' + str(r['month_revenue']))}</tr></table></td></tr>
<tr><td style="padding:6px 28px 28px">
{section('Expiring soon (' + str(len(r['expiring'])) + ')', exp_rows)}
{section('Expired, not renewed - last 7 days (' + str(len(r['recently_expired'])) + ')', gone_rows)}
{section('Not visited for ' + str(r['inactive_days']) + '+ days (' + str(r['absent_total']) + ')', abs_rows)}
{section('Agent activity', [f"WhatsApp: <strong>{m['wa_sent']}</strong> sent, {m['wa_pending']} waiting, {m['wa_failed']} failed", f"Calls: <strong>{m['calls_done']}</strong> placed, {m['calls_pending']} waiting, {m['calls_failed']} failed", f"Skipped: {m['skipped']} (renewed / visited / replied / opted out)"])}
{section('Member replies (' + str(len(r['responses'])) + ')', rep_rows, 'No replies today')}
{section('Needs your attention', fail_rows, 'All messages and calls went through') }
</td></tr>
<tr><td style="background:#0e0f12;padding:16px 28px;font-size:12px;color:#8b93a1">Sent automatically by GymPilot. Manage this report in Settings &rarr; Daily report.</td></tr>
</table></td></tr></table></body></html>"""


def render(report):
    subject = f"Daily report - {report['gym']} - {report['date']}"
    return subject, render_text(report), render_html(report)


def _claim(db, gym, day):
    """Get-or-create today's log row; the unique constraint makes concurrent workers safe."""
    log = db.scalar(select(DailyReport).where(DailyReport.gym_id == gym.id, DailyReport.report_date == day))
    if log:
        return log, False
    log = DailyReport(gym_id=gym.id, report_date=day, status="PENDING")
    db.add(log)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return db.scalar(select(DailyReport).where(DailyReport.gym_id == gym.id, DailyReport.report_date == day)), False
    return log, True


def deliver(db, gym, mailer, day=None, channel="smtp", force=False):
    """Build and e-mail one report. Returns the DailyReport row.

    ``mailer(to, subject, text, html)`` returns True when sent, False when SMTP is not
    configured, and raises on a delivery error.
    """
    day = day or ist_now().date()
    log, _ = _claim(db, gym, day)
    if log.status == "SENT" and not force:
        return log
    to, _source = owner_email(db, gym)
    report = build_report(db, gym, day)
    subject, text, body_html = render(report)
    log.subject, log.body_text, log.body_html, log.recipient, log.channel = subject, text, body_html, to, channel
    if not to:
        log.status, log.error = "NO_RECIPIENT", "No owner e-mail address is available"
        db.commit()
        return log
    try:
        sent = mailer(to, subject, text, body_html)
    except Exception as exc:  # delivery failure: keep the text so the owner can still read it in the app
        log.attempts += 1
        log.status = "FAILED" if log.attempts >= MAX_ATTEMPTS else "RETRYING"
        log.error = str(exc)[:200]
    else:
        if sent:
            log.attempts += 1
            log.status, log.error = "SENT", ""
        else:
            log.status, log.error = "NO_SMTP", "SMTP is not configured; report stored in the dashboard only"
    db.commit()
    return log


def deliver_due(db, gym, mailer):
    """Worker hook: send once the report hour (REPORT_HOUR, IST) has passed, once per day."""
    if gym.suspended or not gym.report_on:
        return None
    current = ist_now()
    if current.hour < report_hour():
        return None
    day = current.date()
    log = db.scalar(select(DailyReport).where(DailyReport.gym_id == gym.id, DailyReport.report_date == day))
    if log:
        if log.status in ("SENT", "FAILED", "NO_RECIPIENT"):
            return None
        if utcnow() - (log.updated or log.created) < RETRY_AFTER:
            return None
    return deliver(db, gym, mailer, day=day)






def inr(value):
    """Indian digit grouping: 1234567 -> 12,34,567."""
    digits = str(int(value))
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join(groups + [tail])


def whatsapp_summary(db, gym, day):
    """Variables {{1}}..{{5}} of the ``owner_daily_report`` template.

    Active = more than 2 days left, expiring = 0-2 days left, pending = expired.
    Collection comes from the payment records, so two payments in a day both count.
    """
    active = expiring = pending = 0
    for expiry in db.scalars(select(Member.expiry).where(Member.gym_id == gym.id)):
        left = (expiry - day).days
        if left < 0:
            pending += 1
        elif left <= 2:
            expiring += 1
        else:
            active += 1
    collection = db.scalar(
        select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.gym_id == gym.id, Payment.paid_on == day)
    ) or 0
    return [reminders.short_date(day), str(active), str(expiring), str(pending), inr(collection)]


def deliver_whatsapp_due(db, gym, sender):
    """Worker hook: WhatsApp the owner once a day after REPORT_HOUR.

    ``sender(gym_id, phone, params, template)`` returns a provider id ("mock" without
    credentials) and raises on failure.
    """
    template = os.getenv("WA_TEMPLATE_REPORT", "owner_daily_report").strip()
    if gym.suspended or not gym.report_on or not gym.report_phone or not template:
        return None
    current = ist_now()
    if current.hour < report_hour():
        return None
    day = current.date()
    log = db.scalar(select(OwnerWaReport).where(OwnerWaReport.gym_id == gym.id, OwnerWaReport.report_date == day))
    if log:
        if log.status in ("SENT", "MOCK", "FAILED") or utcnow() - log.updated < RETRY_AFTER:
            return None
    else:
        log = OwnerWaReport(gym_id=gym.id, report_date=day, attempts=0)
        db.add(log)
        try:
            db.commit()
        except IntegrityError:  # another worker claimed today's report
            db.rollback()
            return None
    log.attempts += 1
    try:
        provider = sender(gym.id, gym.report_phone, whatsapp_summary(db, gym, day), template)
    except Exception as exc:
        log.status = "FAILED" if log.attempts >= MAX_ATTEMPTS else "RETRYING"
        log.error = str(exc)[:200]
    else:
        log.status, log.error = ("MOCK" if provider == "mock" else "SENT"), ""
    db.commit()
    return log
