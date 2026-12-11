import datetime as dt
import hmac

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

import extras
from app import (
    PLANS,
    IST,
    add_months,
    cur,
    date_range,
    emit,
    hp,
    master,
    mask,
    now,
    owner,
    phone_of,
    queue,
    run_jobs,
    scan,
    sign,
    site_url,
    today,
    tokres,
    user_permissions,
)
from gympilot_core.audit import record_audit
from gympilot_core.database import get_db
from gympilot_core.models import (
    Attendance,
    Branch,
    Gym,
    GymMemberTicket,
    GymProfile,
    Job,
    Member,
    MemberBranch,
    Payment,
    User,
)
from gympilot_core.schemas import GymSettings, Login, MemberCreate, PaymentRecord, RegisterGym

router = APIRouter()


@router.post("/register")
def register(b: RegisterGym, db: Session = Depends(get_db)):
    if len(b.password) < 8:
        raise HTTPException(400, "Password min 8 chars")
    if db.scalar(select(User.id).where(User.email == b.email)):
        raise HTTPException(400, "Email exists")
    gym = Gym(name=b.gym)
    db.add(gym)
    db.flush()
    gym.public_id = f"GYM-{10000 + gym.id}"
    user = User(gym_id=gym.id, email=b.email, pw=hp(b.password))
    db.add(user)
    db.flush()
    record_audit(
        db,
        actor=user,
        gym_id=gym.id,
        action="GYM_REGISTERED",
        entity="gym",
        entity_id=gym.id,
        after={"name": gym.name, "public_id": gym.public_id},
    )
    db.commit()
    extras.send_verify(db, user)
    return tokres(user, db)


@router.post("/login")
def login(b: Login, db: Session = Depends(get_db)):
    extras.throttle(b.email)
    user = db.scalar(select(User).where(User.email == b.email))
    if not user or not hmac.compare_digest(hp(b.password, user.pw.split("$")[0]), user.pw):
        raise HTTPException(401, "Bad credentials")
    extras.mfa_gate(db, user, b.code)
    return tokres(user, db)


@router.get("/access")
def access(user: User = Depends(cur), db: Session = Depends(get_db)):
    return {"role": user.role, "permissions": user_permissions(user, db)}


@router.post("/members")
def add_member(
    b: MemberCreate,
    gym: Gym = Depends(owner),
    user: User = Depends(cur),
    db: Session = Depends(get_db),
):
    if b.plan not in PLANS:
        raise HTTPException(400, "Bad plan")
    extras.check_limit(db, gym)
    if b.transaction_id and db.scalar(
        select(Payment.id).where(Payment.transaction_id == b.transaction_id)
    ):
        raise HTTPException(409, "This UPI transaction ID has already been recorded")
    phone = phone_of(b.phone)
    if db.scalar(select(Member.id).where(Member.gym_id == gym.id, Member.phone == phone)):
        raise HTTPException(400, "Duplicate phone")
    gym = db.scalar(select(Gym).where(Gym.id == gym.id).with_for_update())
    gym.seq += 1
    join_date = b.join_date or today()
    member = Member(
        gym_id=gym.id,
        code=f"MEM-{gym.public_id}-{gym.seq:05d}",
        name=b.name.strip(),
        phone=phone,
        plan=b.plan,
        amount=b.amount,
        join_date=join_date,
        expiry=add_months(join_date, PLANS[b.plan]),
        consent_wa=b.consent_wa,
        consent_call=b.consent_call,
    )
    db.add(member)
    db.flush()
    if b.amount:
        db.add(
            Payment(
                gym_id=gym.id,
                member_id=member.id,
                amount=b.amount,
                method=b.method,
                upi_id=b.upi_id,
                upi_app=b.upi_app,
                transaction_id=b.transaction_id or None,
                paid_on=join_date,
            )
        )
    queue(
        db,
        gym,
        member,
        "WELCOME",
        f"Welcome to {gym.name}, {member.name.split()[0]}! Your membership is valid till {member.expiry}.",
    )
    record_audit(
        db,
        actor=user,
        gym_id=gym.id,
        action="MEMBER_CREATED",
        entity="member",
        entity_id=member.id,
        after={"code": member.code, "plan": member.plan, "expiry": str(member.expiry)},
    )
    db.commit()
    emit(
        "MEMBER_CREATED",
        gym_id=gym.id,
        member_id=member.id,
        gym=gym.name,
        public_id=gym.public_id,
        member=member.name,
        phone=mask(member.phone),
        detail=f"{member.plan} till {member.expiry} Rs{b.amount}",
    )
    return {"id": member.id, "code": member.code}


def mine(db: Session, gym: Gym, member_id: int) -> Member:
    member = db.get(Member, member_id)
    if not member or member.gym_id != gym.id:
        raise HTTPException(404)
    return member


@router.get("/members")
def members(
    start_date: dt.date | None = None,
    end_date: dt.date | None = None,
    q: str = "",
    subscription: str = "",
    gym: Gym = Depends(owner),
    db: Session = Depends(get_db),
):
    start, end = date_range(start_date, end_date)
    clauses = [Member.gym_id == gym.id]
    if start:
        clauses.append(Member.join_date >= start)
    if end:
        clauses.append(Member.join_date <= end)
    if q.strip():
        term = q.strip()
        matches = [
            Member.name.ilike(f"%{term}%"),
            Member.code.ilike(f"%{term}%"),
            Member.phone.ilike(f"%{term}%"),
        ]
        digits = "".join(char for char in term if char.isdigit())
        if digits and digits != term:
            matches.append(Member.phone.ilike(f"%{digits}%"))
        if term.isdecimal() and len(term) <= 12:
            matches.append(Member.id == int(term))
        clauses.append(or_(*matches))
    if subscription in PLANS:
        clauses.append(Member.plan == subscription)
    elif subscription == "Active":
        clauses.append(Member.expiry >= today())
    elif subscription == "Expired":
        clauses.append(Member.expiry < today())
    elif subscription:
        raise HTTPException(400, "Invalid membership filter")
    current_day = today()
    return [
        {
            "id": member.id,
            "code": member.code,
            "name": member.name,
            "phone": member.phone[:2] + "******" + member.phone[-2:],
            "plan": member.plan,
            "join_date": str(member.join_date),
            "expiry": str(member.expiry),
            "last_visit": str(member.last_visit or ""),
            "status": "Active" if member.expiry >= current_day else "Expired",
            "wa": member.consent_wa,
            "call": member.consent_call,
            "opted_out": member.opted_out,
        }
        for member in db.scalars(
            select(Member).where(*clauses).order_by(Member.id.desc())
        )
    ]


@router.get("/members/{member_id}")
def member_detail(
    member_id: int,
    gym: Gym = Depends(owner),
    db: Session = Depends(get_db),
):
    member = mine(db, gym, member_id)
    current_day = today()
    assignment = db.scalar(
        select(MemberBranch).where(MemberBranch.member_id == member_id)
    )
    branch = (
        db.get(Branch, assignment.branch_id)
        if assignment and assignment.gym_id == gym.id
        else None
    )
    tickets = db.scalars(
        select(GymMemberTicket)
        .where(GymMemberTicket.member_id == member_id)
        .order_by(GymMemberTicket.created_at.desc())
    )
    return {
        "id": member.id,
        "code": member.code,
        "name": member.name,
        "phone": member.phone,
        "plan": member.plan,
        "amount": member.amount,
        "join_date": str(member.join_date),
        "expiry": str(member.expiry),
        "status": "Active" if member.expiry >= current_day else "Expired",
        "last_visit": str(member.last_visit or ""),
        "consent_wa": member.consent_wa,
        "consent_call": member.consent_call,
        "opted_out": member.opted_out,
        "branch": branch.name if branch else "",
        "payments": [
            {
                "amount": payment.amount,
                "method": payment.method,
                "upi_id": payment.upi_id,
                "upi_app": payment.upi_app,
                "transaction_id": payment.transaction_id,
                "paid_on": str(payment.paid_on),
            }
            for payment in db.scalars(
                select(Payment)
                .where(Payment.member_id == member_id)
                .order_by(Payment.paid_on.desc(), Payment.id.desc())
                .limit(50)
            )
        ],
        "attendance": [
            str(visit.day)
            for visit in db.scalars(
                select(Attendance)
                .where(Attendance.member_id == member_id)
                .order_by(Attendance.day.desc())
                .limit(90)
            )
        ],
        "support_tickets": [
            {
                "id": ticket.id,
                "subject": ticket.subject,
                "status": ticket.status,
                "created_at": ticket.created_at.isoformat(),
            }
            for ticket in tickets
        ],
    }


@router.post("/members/{member_id}/pay")
def pay(
    member_id: int,
    b: PaymentRecord,
    gym: Gym = Depends(owner),
    user: User = Depends(cur),
    db: Session = Depends(get_db),
):
    member = mine(db, gym, member_id)
    if b.plan not in PLANS:
        raise HTTPException(400, "Bad plan")
    if b.transaction_id and db.scalar(
        select(Payment.id).where(Payment.transaction_id == b.transaction_id)
    ):
        raise HTTPException(409, "This UPI transaction ID has already been recorded")
    before = {"plan": member.plan, "expiry": str(member.expiry), "amount": member.amount}
    base = member.expiry if member.expiry > today() else today()
    member.expiry = add_months(base, PLANS[b.plan])
    member.plan = b.plan
    member.amount = b.amount
    db.add(
        Payment(
            gym_id=gym.id,
            member_id=member.id,
            amount=b.amount,
            method=b.method,
            upi_id=b.upi_id,
            upi_app=b.upi_app,
            transaction_id=b.transaction_id or None,
            paid_on=today(),
        )
    )
    for job in db.scalars(
        select(Job).where(
            Job.member_id == member.id,
            Job.purpose == "EXP",
            Job.status.in_(("PENDING", "RETRYING")),
        )
    ):
        job.status = "CANCELLED"
    queue(
        db,
        gym,
        member,
        "RECEIPT",
        f"Payment of Rs{b.amount} received. Membership valid till {member.expiry}. Thank you!",
        ref=str(member.expiry),
    )
    record_audit(
        db,
        actor=user,
        gym_id=gym.id,
        action="MEMBERSHIP_RENEWED",
        entity="member",
        entity_id=member.id,
        before=before,
        after={"plan": member.plan, "expiry": str(member.expiry), "amount": member.amount},
    )
    db.commit()
    emit(
        "PAYMENT",
        gym_id=gym.id,
        member_id=member.id,
        gym=gym.name,
        public_id=gym.public_id,
        member=member.name,
        phone=mask(member.phone),
        detail=f"{b.plan} Rs{b.amount} new expiry {member.expiry}",
    )
    return {"expiry": str(member.expiry)}


@router.post("/members/{member_id}/checkin")
def checkin(
    member_id: int,
    background_tasks: BackgroundTasks,
    gym: Gym = Depends(owner),
    user: User = Depends(cur),
    db: Session = Depends(get_db),
):
    member = mine(db, gym, member_id)
    current_day = today()
    if member.expiry < current_day:
        raise HTTPException(400, "Membership expired")
    if not db.scalar(
        select(Attendance.id).where(
            Attendance.member_id == member.id,
            Attendance.day == current_day,
        )
    ):
        db.add(Attendance(gym_id=gym.id, member_id=member.id, day=current_day))
    member.last_visit = current_day
    for job in db.scalars(
        select(Job).where(
            Job.member_id == member.id,
            Job.purpose == "INACT",
            Job.status.in_(("PENDING", "RETRYING")),
        )
    ):
        job.status = "CANCELLED"
    record_audit(
        db,
        actor=user,
        gym_id=gym.id,
        action="ATTENDANCE_RECORDED",
        entity="member",
        entity_id=member.id,
        after={"day": str(current_day), "source": "owner_or_staff"},
    )
    db.commit()
    background_tasks.add_task(extras.sync_for_gym, gym.id)
    emit(
        "CHECKIN",
        gym_id=gym.id,
        member_id=member.id,
        gym=gym.name,
        public_id=gym.public_id,
        member=member.name,
        phone=mask(member.phone),
        detail=str(current_day),
    )
    return {"ok": True}


@router.post("/members/{member_id}/optout")
def optout(
    member_id: int,
    gym: Gym = Depends(owner),
    user: User = Depends(cur),
    db: Session = Depends(get_db),
):
    member = mine(db, gym, member_id)
    member.opted_out = True
    for job in db.scalars(
        select(Job).where(
            Job.member_id == member.id,
            Job.status.in_(("PENDING", "RETRYING")),
        )
    ):
        job.status = "CANCELLED"
    record_audit(
        db,
        actor=user,
        gym_id=gym.id,
        action="MEMBER_MESSAGING_OPTED_OUT",
        entity="member",
        entity_id=member.id,
        after={"opted_out": True},
    )
    db.commit()
    return {"ok": True}


@router.post("/members/{member_id}/optin")
def optin(
    member_id: int,
    gym: Gym = Depends(owner),
    user: User = Depends(cur),
    db: Session = Depends(get_db),
):
    member = mine(db, gym, member_id)
    member.opted_out = False
    record_audit(
        db,
        actor=user,
        gym_id=gym.id,
        action="MEMBER_MESSAGING_OPTED_IN",
        entity="member",
        entity_id=member.id,
        after={"opted_out": False},
    )
    db.commit()
    return {"ok": True}


@router.get("/dashboard")
def dash(
    request: Request,
    start_date: dt.date | None = None,
    end_date: dt.date | None = None,
    gym: Gym = Depends(owner),
    db: Session = Depends(get_db),
):
    current_day = today()
    start, end = date_range(start_date, end_date, 29)
    gym_members = list(db.scalars(select(Member).where(Member.gym_id == gym.id)))
    range_members = [member for member in gym_members if start <= member.join_date <= end]
    payments = list(
        db.scalars(
            select(Payment).where(
                Payment.gym_id == gym.id,
                Payment.paid_on >= start,
                Payment.paid_on <= end,
            )
        )
    )
    visits = list(
        db.scalars(
            select(Attendance).where(
                Attendance.gym_id == gym.id,
                Attendance.day >= start,
                Attendance.day <= end,
            )
        )
    )
    monthly = (end - start).days > 90
    if monthly:
        buckets = []
        cursor = start.replace(day=1)
        while cursor <= end:
            buckets.append(cursor)
            cursor = add_months(cursor, 1)
        bucket_for = lambda value: value.replace(day=1)
        label_for = lambda value: value.strftime("%b %Y")
    else:
        buckets = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
        bucket_for = lambda value: value
        label_for = lambda value: value.strftime("%d %b")
    revenue = {bucket: 0 for bucket in buckets}
    attendance = {bucket: 0 for bucket in buckets}
    for payment in payments:
        revenue[bucket_for(payment.paid_on)] += payment.amount
    for visit in visits:
        attendance[bucket_for(visit.day)] += 1
    profile = db.scalar(select(GymProfile).where(GymProfile.gym_id == gym.id))
    owner_email = (
        db.scalar(select(User.email).where(User.gym_id == gym.id, User.role == "OWNER"))
        or ""
    )
    month_start = current_day.replace(day=1)
    return {
        "gym": gym.name,
        "owner_name": (
            profile.owner_name.strip()
            if profile and profile.owner_name.strip()
            else owner_email
        ),
        "public_id": gym.public_id,
        "public_url": site_url(request),
        "range_start": str(start),
        "range_end": str(end),
        "total": len(gym_members),
        "active": sum(member.expiry >= current_day for member in gym_members),
        "expired": sum(member.expiry < current_day for member in gym_members),
        "expiring7": sum(
            0 <= (member.expiry - current_day).days <= 7 for member in gym_members
        ),
        "inactive": sum(
            member.expiry >= current_day
            and (current_day - (member.last_visit or member.join_date)).days
            >= gym.inactive_days
            for member in gym_members
        ),
        "today_attendance": db.scalar(
            select(func.count())
            .select_from(Attendance)
            .where(Attendance.gym_id == gym.id, Attendance.day == current_day)
        ),
        "today_collection": db.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.gym_id == gym.id, Payment.paid_on == current_day
            )
        )
        or 0,
        "month_revenue": db.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.gym_id == gym.id,
                Payment.paid_on >= month_start,
                Payment.paid_on <= current_day,
            )
        )
        or 0,
        "period_members": len(range_members),
        "period_revenue": sum(payment.amount for payment in payments),
        "period_checkins": len(visits),
        "trends": {
            "revenue": [
                {"label": label_for(bucket), "revenue": revenue[bucket]}
                for bucket in buckets
            ],
            "attendance": [
                {"label": label_for(bucket), "visits": attendance[bucket]}
                for bucket in buckets
            ],
        },
        "settings": {
            key: getattr(gym, key)
            for key in ("wa_on", "call_on", "paused", "q_start", "q_end", "inactive_days")
        },
    }


@router.put("/settings")
def settings(
    b: GymSettings,
    gym: Gym = Depends(owner),
    user: User = Depends(cur),
    db: Session = Depends(get_db),
):
    before = {key: getattr(gym, key) for key in b.model_dump()}
    for key, value in b.model_dump().items():
        setattr(gym, key, value)
    after = {key: getattr(gym, key) for key in b.model_dump()}
    record_audit(
        db,
        actor=user,
        gym_id=gym.id,
        action="GYM_SETTINGS_UPDATED",
        entity="gym",
        entity_id=gym.id,
        before=before,
        after=after,
    )
    db.commit()
    return {"ok": True}


@router.get("/jobs")
def jobs(
    start_date: dt.date | None = None,
    end_date: dt.date | None = None,
    gym: Gym = Depends(owner),
    db: Session = Depends(get_db),
):
    start, end = date_range(start_date, end_date)
    clauses = [Job.gym_id == gym.id]
    if start:
        clauses.append(Job.created >= dt.datetime.combine(start, dt.time.min) - IST)
    if end:
        clauses.append(Job.created < dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min) - IST)
    query = (
        select(Job, Member.name)
        .join(Member, Member.id == Job.member_id)
        .where(*clauses)
        .order_by(Job.id.desc())
        .limit(100)
    )
    return [
        {
            "id": job.id,
            "member": name,
            "kind": job.kind,
            "purpose": job.purpose,
            "status": job.status,
            "provider": job.provider,
            "provider_status": job.provider_status,
            "dispatch_started_at": job.dispatch_started_at.isoformat() if job.dispatch_started_at else None,
            "dispatched_at": job.dispatched_at.isoformat() if job.dispatched_at else None,
            "tries": job.tries,
            "error": job.error,
            "text": job.text,
        }
        for job, name in db.execute(query)
    ]


@router.post("/jobs/{job_id}/retry")
def retry(job_id: int, gym: Gym = Depends(owner), db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if not job or job.gym_id != gym.id:
        raise HTTPException(404)
    if job.status not in ("FAILED", "RETRYING"):
        raise HTTPException(409, "Only failed or retrying jobs can be retried")
    if job.provider_status == "dispatch_outcome_unknown":
        raise HTTPException(409, "Call outcome is unknown; verify it with Exotel before retrying")
    job.status = "PENDING"
    job.tries = 0
    job.run_at = now()
    job.provider = ""
    job.provider_status = ""
    job.dispatch_started_at = None
    db.commit()
    return {"ok": True}


@router.post("/agent/run")
def run_now(gym: Gym = Depends(owner), db: Session = Depends(get_db)):
    scan(db, gym)
    run_jobs(db, gym)
    return {"ok": True}


@router.get("/admin/overview")
def admin(_: User = Depends(master), db: Session = Depends(get_db)):
    rows = []
    for gym in db.scalars(select(Gym)):
        count = lambda model, *where: db.scalar(
            select(func.count()).select_from(model).where(model.gym_id == gym.id, *where)
        )
        rows.append(
            {
                "id": gym.id,
                "public_id": gym.public_id,
                "name": gym.name,
                "members": count(Member),
                "sent": count(Job, Job.status == "SENT"),
                "failed": count(Job, Job.status == "FAILED"),
                "suspended": gym.suspended,
                "revenue": db.scalar(
                    select(func.coalesce(func.sum(Payment.amount), 0)).where(
                        Payment.gym_id == gym.id
                    )
                ),
            }
        )
    return {
        "gyms": rows,
        "total_gyms": len(rows),
        "total_members": sum(row["members"] for row in rows),
        "pending_jobs": db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.status.in_(("PENDING", "RETRYING")))
        ),
        "failed_jobs": sum(row["failed"] for row in rows),
    }


@router.post("/admin/gyms/{gym_id}/toggle")
def toggle(gym_id: int, user: User = Depends(master), db: Session = Depends(get_db)):
    gym = db.get(Gym, gym_id)
    if not gym:
        raise HTTPException(404, "Gym not found")
    before = {"suspended": gym.suspended}
    gym.suspended = not gym.suspended
    record_audit(
        db,
        actor=user,
        gym_id=gym_id,
        action="GYM_SUSPENSION_CHANGED",
        entity="gym",
        entity_id=gym_id,
        before=before,
        after={"suspended": gym.suspended},
    )
    db.commit()
    return {"suspended": gym.suspended}
