"""Project-owner (MASTER) access to every gym's data, and complete per-gym backups.

Why this exists: if a gym owner loses their data, the platform owner must be able to see it and hand it back.
Everything here is read-only, restricted to the MASTER role (not platform staff) and audited:
  * list endpoints show full, unmasked details of members, payments, attendance and users of any gym;
  * /backup.xlsx and /backup.json export the gym's whole history in one file;
  * /members-import.csv is the member list in the exact format of the owner's Import page, so a gym can be re-seeded.
Never exposed: password hashes, MFA secrets, WhatsApp/Exotel/Google tokens.
"""
import csv
import datetime as dt
import io
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import func, or_, select

from app import IST, platform_owner, today
from .audit import record_audit
from .database import get_db
from .models import (
    Attendance, AuditLog, Branch, EV, Gym, GymMemberTicket, GymMemberTicketMessage, GymProfile, GymSub, Job, Member,
    MemberBranch, Notif, Payment, PlatformStaffPerm, StaffPerm, SubPlan, SubscriptionPayment, SupportTicket,
    SupportTicketMessage, User, UserMfa,
)

router = APIRouter()
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def gym_or_404(db, gid: int) -> Gym:
    gym = db.get(Gym, gid)
    if not gym:
        raise HTTPException(404, "Gym not found")
    return gym


def paging(limit: int, offset: int) -> tuple[int, int]:
    return min(max(limit, 1), 500), max(offset, 0)


def stamp(value) -> str:
    """Datetimes are stored in UTC; admins read them in IST. Dates stay dates."""
    if isinstance(value, dt.datetime):
        return (value + IST).strftime("%Y-%m-%d %H:%M")
    return str(value) if value is not None else ""


def audit_view(db, usr, gid, section, **detail):
    record_audit(db, actor=usr, gym_id=gid, action="ADMIN_VIEWED_GYM_DATA", entity="gym", entity_id=gid,
                 after={"section": section, **detail})
    db.commit()


def user_dicts(db, users) -> list[dict]:
    """Safe user views (no password hash, no MFA secret) with bulk look-ups for the whole page."""
    ids = [u.id for u in users]
    gyms = {g.id: g for g in db.scalars(select(Gym).where(Gym.id.in_({u.gym_id for u in users if u.gym_id})))} if users else {}
    mfa = dict(db.execute(select(UserMfa.user_id, UserMfa.enabled).where(UserMfa.user_id.in_(ids))).all()) if ids else {}
    verified = dict(db.execute(select(EV.user_id, EV.verified).where(EV.user_id.in_(ids))).all()) if ids else {}
    staff = dict(db.execute(select(StaffPerm.user_id, StaffPerm.perms).where(StaffPerm.user_id.in_(ids))).all()) if ids else {}
    platform = dict(db.execute(select(PlatformStaffPerm.user_id, PlatformStaffPerm.perms).where(PlatformStaffPerm.user_id.in_(ids))).all()) if ids else {}
    out = []
    for u in users:
        g = gyms.get(u.gym_id)
        perms = staff.get(u.id) or platform.get(u.id) or ""
        out.append({"id": u.id, "email": u.email, "role": u.role, "gym_id": u.gym_id,
                    "gym_name": g.name if g else "", "gym_public_id": g.public_id if g else "",
                    "permissions": [p for p in perms.split(",") if p],
                    "mfa_enabled": bool(mfa.get(u.id)), "email_verified": bool(verified.get(u.id))})
    return out


# ------------------------------------------------------------------ users
@router.get("/admin/users")
def admin_users(q: str = "", role: str = "", gym_id: int | None = None, limit: int = 100, offset: int = 0,
                usr=Depends(platform_owner), db=Depends(get_db)):
    limit, offset = paging(limit, offset)
    conditions = []
    if q.strip():
        term = f"%{q.strip()}%"
        conditions.append(or_(User.email.ilike(term), Gym.name.ilike(term), Gym.public_id.ilike(term)))
    if role.strip():
        conditions.append(User.role == role.strip().upper())
    if gym_id:
        conditions.append(User.gym_id == gym_id)
    base = select(User).outerjoin(Gym, Gym.id == User.gym_id).where(*conditions)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(db.scalars(base.order_by(User.id).limit(limit).offset(offset)))
    return {"total": total, "limit": limit, "offset": offset, "users": user_dicts(db, rows)}


@router.get("/admin/users/{uid}")
def admin_user(uid: int, usr=Depends(platform_owner), db=Depends(get_db)):
    target = db.get(User, uid)
    if not target:
        raise HTTPException(404, "User not found")
    detail = user_dicts(db, [target])[0]
    gym = db.get(Gym, target.gym_id) if target.gym_id else None
    if gym:
        import extras  # lazy: extras imports app, which imports this module
        sub, status, left = extras.plan_state(db, gym.id)
        plan = db.get(SubPlan, sub.plan_id) if sub.plan_id else None
        detail["gym"] = {"id": gym.id, "public_id": gym.public_id, "name": gym.name, "suspended": gym.suspended,
                         "plan": plan.name if plan else "No plan", "plan_status": status,
                         "plan_ends": str(sub.ends) if sub.plan_id else "", "days_left": left if sub.plan_id else None}
    recent = db.scalars(select(AuditLog).where(AuditLog.actor_user_id == uid).order_by(AuditLog.id.desc()).limit(25))
    detail["recent_activity"] = [{"at": stamp(a.created_at), "action": a.action, "entity": a.entity, "entity_id": a.entity_id} for a in recent]
    record_audit(db, actor=usr, gym_id=target.gym_id, action="ADMIN_VIEWED_USER", entity="user", entity_id=uid)
    db.commit()
    return detail


@router.get("/admin/gyms/{gid}/users")
def admin_gym_users(gid: int, usr=Depends(platform_owner), db=Depends(get_db)):
    gym_or_404(db, gid)
    return user_dicts(db, list(db.scalars(select(User).where(User.gym_id == gid).order_by(User.role.desc(), User.id))))


# ------------------------------------------------------------------ gym data (full, unmasked)
@router.get("/admin/gyms/{gid}/members")
def admin_gym_members(gid: int, q: str = "", status: str = "", limit: int = 100, offset: int = 0,
                      usr=Depends(platform_owner), db=Depends(get_db)):
    gym_or_404(db, gid)
    limit, offset = paging(limit, offset)
    conditions = [Member.gym_id == gid]
    if q.strip():
        term = f"%{q.strip()}%"
        conditions.append(or_(Member.name.ilike(term), Member.phone.ilike(term), Member.code.ilike(term)))
    if status == "active":
        conditions.append(Member.expiry >= today())
    elif status == "expired":
        conditions.append(Member.expiry < today())
    total = db.scalar(select(func.count()).select_from(Member).where(*conditions)) or 0
    branch_names = dict(db.execute(select(MemberBranch.member_id, Branch.name).join(Branch, Branch.id == MemberBranch.branch_id).where(MemberBranch.gym_id == gid)).all())
    rows = db.scalars(select(Member).where(*conditions).order_by(Member.id.desc()).limit(limit).offset(offset))
    t = today()
    if offset == 0:
        audit_view(db, usr, gid, "members", q=q, status=status)
    return {"total": total, "limit": limit, "offset": offset, "members": [
        {"id": m.id, "code": m.code, "name": m.name, "phone": m.phone, "plan": m.plan, "amount": m.amount,
         "join_date": str(m.join_date), "expiry": str(m.expiry), "status": "Active" if m.expiry >= t else "Expired",
         "last_visit": str(m.last_visit or ""), "consent_whatsapp": m.consent_wa, "consent_call": m.consent_call,
         "opted_out": m.opted_out, "language": m.language, "branch": branch_names.get(m.id, "")} for m in rows]}


@router.get("/admin/gyms/{gid}/payments")
def admin_gym_payments(gid: int, start_date: dt.date | None = None, end_date: dt.date | None = None,
                       limit: int = 100, offset: int = 0, usr=Depends(platform_owner), db=Depends(get_db)):
    gym_or_404(db, gid)
    limit, offset = paging(limit, offset)
    conditions = [Payment.gym_id == gid]
    if start_date:
        conditions.append(Payment.paid_on >= start_date)
    if end_date:
        conditions.append(Payment.paid_on <= end_date)
    total = db.scalar(select(func.count()).select_from(Payment).where(*conditions)) or 0
    amount = db.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(*conditions)) or 0
    rows = db.execute(select(Payment, Member).join(Member, Member.id == Payment.member_id).where(*conditions)
                      .order_by(Payment.paid_on.desc(), Payment.id.desc()).limit(limit).offset(offset))
    if offset == 0:
        audit_view(db, usr, gid, "payments")
    return {"total": total, "total_amount": amount, "limit": limit, "offset": offset, "payments": [
        {"id": p.id, "member_code": m.code, "member": m.name, "phone": m.phone, "amount": p.amount, "method": p.method,
         "upi_app": p.upi_app, "upi_id": p.upi_id, "transaction_id": p.transaction_id or "", "paid_on": str(p.paid_on)}
        for p, m in rows]}


@router.get("/admin/gyms/{gid}/attendance")
def admin_gym_attendance(gid: int, start_date: dt.date | None = None, end_date: dt.date | None = None,
                         limit: int = 100, offset: int = 0, usr=Depends(platform_owner), db=Depends(get_db)):
    gym_or_404(db, gid)
    limit, offset = paging(limit, offset)
    conditions = [Attendance.gym_id == gid]
    if start_date:
        conditions.append(Attendance.day >= start_date)
    if end_date:
        conditions.append(Attendance.day <= end_date)
    total = db.scalar(select(func.count()).select_from(Attendance).where(*conditions)) or 0
    rows = db.execute(select(Attendance, Member).join(Member, Member.id == Attendance.member_id).where(*conditions)
                      .order_by(Attendance.day.desc(), Attendance.id.desc()).limit(limit).offset(offset))
    if offset == 0:
        audit_view(db, usr, gid, "attendance")
    return {"total": total, "limit": limit, "offset": offset, "attendance": [
        {"id": a.id, "member_code": m.code, "member": m.name, "phone": m.phone, "day": str(a.day)} for a, m in rows]}


# ------------------------------------------------------------------ complete backup
def gym_tables(db, gid: int) -> dict[str, tuple[list[str], list[list]]]:
    """Every record that belongs to one gym, as {sheet name: (headers, rows)}. Cell values are plain text/numbers."""
    import extras  # lazy: extras imports app, which imports this module
    gym = db.get(Gym, gid)
    profile = db.scalar(select(GymProfile).where(GymProfile.gym_id == gid))
    sub, status, left = extras.plan_state(db, gid)
    plan = db.get(SubPlan, sub.plan_id) if sub.plan_id else None
    members = list(db.scalars(select(Member).where(Member.gym_id == gid).order_by(Member.id)))
    code_of = {m.id: (m.code, m.name) for m in members}
    branch_names = dict(db.execute(select(MemberBranch.member_id, Branch.name).join(Branch, Branch.id == MemberBranch.branch_id).where(MemberBranch.gym_id == gid)).all())
    tables: dict[str, tuple[list[str], list[list]]] = {}

    fields = [("Gym ID", gym.id), ("Public ID", gym.public_id), ("Name", gym.name), ("Suspended", gym.suspended),
              ("Plan", plan.name if plan else "No plan"), ("Plan status", status), ("Plan ends", str(sub.ends) if sub.plan_id else ""),
              ("Days left", left if sub.plan_id else ""), ("WhatsApp automation", gym.wa_on), ("Call automation", gym.call_on),
              ("Automations paused", gym.paused), ("Quiet hours start", gym.q_start), ("Quiet hours end", gym.q_end),
              ("Inactive days", gym.inactive_days), ("Daily call limit", gym.call_limit), ("Report e-mail", gym.report_email),
              ("Report WhatsApp", gym.report_phone), ("Google Sheet ID", gym.google_sheet_id)]
    for key in ("owner_name", "contact_phone", "contact_email", "address", "city", "state", "postal_code", "website", "opening_hours"):
        fields.append((key.replace("_", " ").capitalize(), getattr(profile, key, "") if profile else ""))
    tables["Gym"] = (["Field", "Value"], [[k, v] for k, v in fields])

    users = list(db.scalars(select(User).where(User.gym_id == gid).order_by(User.id)))
    tables["Users"] = (["User ID", "Email", "Role", "Permissions", "MFA enabled", "Email verified"],
                       [[u["id"], u["email"], u["role"], ",".join(u["permissions"]), u["mfa_enabled"], u["email_verified"]] for u in user_dicts(db, users)])
    tables["Members"] = (
        ["Member ID", "Code", "Name", "Phone", "Plan", "Amount", "Joined", "Expires", "Last visit", "WhatsApp consent",
         "Call consent", "Opted out", "Language", "Branch"],
        [[m.id, m.code, m.name, m.phone, m.plan, m.amount, str(m.join_date), str(m.expiry), str(m.last_visit or ""),
          m.consent_wa, m.consent_call, m.opted_out, m.language, branch_names.get(m.id, "")] for m in members])
    tables["Payments"] = (
        ["Payment ID", "Member code", "Member", "Amount", "Method", "UPI app", "UPI ID", "Transaction ID", "Paid on"],
        [[p.id, *code_of.get(p.member_id, ("", "")), p.amount, p.method, p.upi_app, p.upi_id, p.transaction_id or "", str(p.paid_on)]
         for p in db.scalars(select(Payment).where(Payment.gym_id == gid).order_by(Payment.id))])
    tables["Attendance"] = (
        ["Attendance ID", "Member code", "Member", "Day"],
        [[a.id, *code_of.get(a.member_id, ("", "")), str(a.day)]
         for a in db.scalars(select(Attendance).where(Attendance.gym_id == gid).order_by(Attendance.day, Attendance.id))])
    tables["Branches"] = (["Branch ID", "Name", "Address"],
                          [[b.id, b.name, b.address] for b in db.scalars(select(Branch).where(Branch.gym_id == gid))])
    tables["GymPilot billing"] = (
        ["Payment ID", "Plan", "Cycle", "Months", "Amount (INR)", "Status", "Created", "Paid"],
        [[x.id, (db.get(SubPlan, x.plan_id).name if db.get(SubPlan, x.plan_id) else ""), x.billing_cycle, x.months,
          x.amount_paise // 100, x.status, stamp(x.created_at), stamp(x.paid_at)]
         for x in db.scalars(select(SubscriptionPayment).where(SubscriptionPayment.gym_id == gid).order_by(SubscriptionPayment.id))])
    tickets = list(db.scalars(select(SupportTicket).where(SupportTicket.gym_id == gid).order_by(SupportTicket.id)))
    tables["Support tickets"] = (["Ticket ID", "Subject", "Description", "Status", "Priority", "Created"],
                                 [[t.id, t.subject, t.description, t.status, t.priority, stamp(t.created_at)] for t in tickets])
    tables["Support messages"] = (
        ["Ticket ID", "User ID", "Message", "Sent"],
        [[m.ticket_id, m.user_id, m.body, stamp(m.created_at)]
         for m in db.scalars(select(SupportTicketMessage).where(SupportTicketMessage.ticket_id.in_([t.id for t in tickets])).order_by(SupportTicketMessage.id))] if tickets else [])
    member_tickets = list(db.scalars(select(GymMemberTicket).where(GymMemberTicket.gym_id == gid).order_by(GymMemberTicket.id)))
    tables["Member tickets"] = (["Ticket ID", "Member code", "Member", "Subject", "Description", "Status", "Created"],
                                [[t.id, *code_of.get(t.member_id, ("", "")), t.subject, t.description, t.status, stamp(t.created_at)] for t in member_tickets])
    tables["Member ticket messages"] = (
        ["Ticket ID", "Sender", "Message", "Sent"],
        [[m.ticket_id, m.sender_role, m.body, stamp(m.created_at)]
         for m in db.scalars(select(GymMemberTicketMessage).where(GymMemberTicketMessage.ticket_id.in_([t.id for t in member_tickets])).order_by(GymMemberTicketMessage.id))] if member_tickets else [])
    tables["Automation jobs"] = (
        ["Job ID", "Member code", "Member", "Channel", "Purpose", "Status", "Attempts", "Error", "Message", "Run at", "Created"],
        [[j.id, *code_of.get(j.member_id, ("", "")), j.kind, j.purpose, j.status, j.tries, j.error, j.text, stamp(j.run_at), stamp(j.created)]
         for j in db.scalars(select(Job).where(Job.gym_id == gid).order_by(Job.id))])
    tables["Notifications"] = (["Kind", "Message", "Read", "Created"],
                               [[n.kind, n.text, n.read, stamp(n.created)] for n in db.scalars(select(Notif).where(Notif.gym_id == gid).order_by(Notif.id))])
    tables["Audit log"] = (
        ["Time", "Actor role", "Action", "Entity", "Entity ID", "Before", "After"],
        [[stamp(a.created_at), a.actor_role, a.action, a.entity, a.entity_id, a.before_json, a.after_json]
         for a in db.scalars(select(AuditLog).where(AuditLog.gym_id == gid).order_by(AuditLog.id))])
    return tables


def safe_cell(value):
    """Stop spreadsheet formula injection from member-typed text."""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def backup_audit(db, usr, gym, fmt, tables):
    record_audit(db, actor=usr, gym_id=gym.id, action="ADMIN_EXPORTED_GYM_BACKUP", entity="gym", entity_id=gym.id,
                 after={"format": fmt, "rows": {name: len(rows) for name, (_, rows) in tables.items()}})
    db.commit()


@router.get("/admin/gyms/{gid}/backup.xlsx")
def admin_gym_backup_xlsx(gid: int, usr=Depends(platform_owner), db=Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    gym = gym_or_404(db, gid)
    tables = gym_tables(db, gid)
    wb = Workbook()
    wb.remove(wb.active)
    for title, (headers, rows) in tables.items():
        ws = wb.create_sheet(title[:31])
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="126B62")
        for row in rows:
            ws.append([safe_cell(v) for v in row])
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = ws.dimensions
        for column in ws.columns:
            width = max((len(str(c.value if c.value is not None else "")) for c in column[:200]), default=0) + 2
            ws.column_dimensions[column[0].column_letter].width = min(max(width, 12), 42)
    out = io.BytesIO()
    wb.save(out)
    backup_audit(db, usr, gym, "xlsx", tables)
    return Response(out.getvalue(), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="gympilot-{gym.public_id}-backup-{today()}.xlsx"'})


@router.get("/admin/gyms/{gid}/backup.json")
def admin_gym_backup_json(gid: int, usr=Depends(platform_owner), db=Depends(get_db)):
    gym = gym_or_404(db, gid)
    tables = gym_tables(db, gid)
    payload = {"format": "gympilot-gym-backup/1", "generated_on": str(today()), "gym": {"id": gym.id, "public_id": gym.public_id, "name": gym.name},
               "tables": {name: [dict(zip(headers, row)) for row in rows] for name, (headers, rows) in tables.items()}}
    backup_audit(db, usr, gym, "json", tables)
    return Response(json.dumps(payload, ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="gympilot-{gym.public_id}-backup-{today()}.json"'})


@router.get("/admin/gyms/{gid}/members-import.csv")
def admin_gym_members_csv(gid: int, usr=Depends(platform_owner), db=Depends(get_db)):
    """The member list in the owner's Import format (name, phone, plan, join_date, expiry, amount): a re-seed file."""
    gym = gym_or_404(db, gid)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["name", "phone", "plan", "join_date", "expiry", "amount"])
    count = 0
    for m in db.scalars(select(Member).where(Member.gym_id == gid).order_by(Member.id)):
        writer.writerow([safe_cell(m.name), m.phone, m.plan, m.join_date, m.expiry, m.amount])
        count += 1
    record_audit(db, actor=usr, gym_id=gid, action="ADMIN_EXPORTED_GYM_BACKUP", entity="gym", entity_id=gid,
                 after={"format": "members-import.csv", "rows": {"Members": count}})
    db.commit()
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="gympilot-{gym.public_id}-members-import.csv"'})
