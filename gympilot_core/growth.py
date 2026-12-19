"""Owner-only earnings page and the gym logo."""
import datetime as dt
import hmac
from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile
from sqlalchemy import select, func

from app import cur, owner, today, hp
from .database import get_db
from .models import GymLogo, Member, Payment, User

router = APIRouter()

@router.get("/workspace")
def workspace(gym=Depends(owner), usr: User = Depends(cur), db=Depends(get_db)):
    """Small identity payload used by the shared navigation on every owner/staff page."""
    owner_email = db.scalar(select(User.email).where(User.gym_id == gym.id, User.role == "OWNER")) or usr.email
    import extras  # lazy: extras imports app, which imports this module
    sub, status, left = extras.plan_state(db, gym.id)
    plan = {"status": status, "locked": status != "ACTIVE", "ends": str(sub.ends) if sub.plan_id else "",
            "days_left": left if sub.plan_id else None, "banner_days": extras.RENEWAL_BANNER_DAYS}
    return {"gym_name": gym.name, "gym_email": owner_email, "viewer_role": usr.role, "plan": plan}


@router.get("/earnings")
def earnings(
    start: dt.date | None = None,
    end: dt.date | None = None,
    earnings_password: str | None = Header(default=None, alias="X-Earnings-Password"),
    usr: User = Depends(cur),
    gym=Depends(owner),
    db=Depends(get_db),
):
    # Staff are denied even if they somehow obtain the owner password.
    if usr.role != "OWNER":
        raise HTTPException(403, "Only the gym owner can view earnings")
    if not earnings_password:
        raise HTTPException(403, "Enter your gym owner password to unlock earnings")
    try:
        salt, _ = usr.pw.split("$", 1)
        valid = hmac.compare_digest(hp(earnings_password, salt), usr.pw)
    except (ValueError, AttributeError):
        valid = False
    if not valid:
        raise HTTPException(403, "Incorrect owner password. Earnings remain locked.")

    end = end or today()
    start = start or end.replace(day=1)
    if start > end or (end - start).days > 366:
        raise HTTPException(400, "Choose a range of up to one year")
    pays = list(db.execute(
        select(Payment, Member.name)
        .join(Member, Member.id == Payment.member_id)
        .where(Payment.gym_id == gym.id, Payment.paid_on >= start, Payment.paid_on <= end)
        .order_by(Payment.paid_on.desc(), Payment.id.desc())
    ))
    daily, methods = {}, {}
    for payment, _ in pays:
        day = str(payment.paid_on)
        daily[day] = daily.get(day, 0) + payment.amount
        methods[payment.method] = methods.get(payment.method, 0) + payment.amount

    current = today()
    month_start = current.replace(day=1)
    year_start = current.replace(month=1, day=1)
    def collection(from_day, to_day):
        return db.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.gym_id == gym.id, Payment.paid_on >= from_day, Payment.paid_on <= to_day
        )) or 0

    labels = [str(start + dt.timedelta(days=i)) for i in range((end - start).days + 1)]
    return {
        "start": str(start), "end": str(end), "total": sum(payment.amount for payment, _ in pays),
        "today": collection(current, current),
        "daily_collection": collection(current, current),
        "monthly_collection": collection(month_start, current),
        "yearly_collection": collection(year_start, current),
        "count": len(pays), "by_method": methods,
        "labels": labels, "values": [daily.get(label, 0) for label in labels],
        "recent": [{"date": str(payment.paid_on), "member": name, "amount": payment.amount, "method": payment.method}
                   for payment, name in pays[:30]],
    }

MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))

def image_type(data):
    for head, mime in MAGIC:
        if data.startswith(head):
            return mime
    return "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None

@router.post("/gym/logo")
async def upload_logo(file: UploadFile = File(...), gym=Depends(owner), db=Depends(get_db)):
    data = await file.read(400_001)
    if len(data) > 400_000:
        raise HTTPException(400, "Picture must be under 400 KB")
    mime = image_type(data)
    if not mime:
        raise HTTPException(400, "Use a PNG, JPEG or WebP picture")
    row = db.scalar(select(GymLogo).where(GymLogo.gym_id == gym.id))
    if not row:
        row = GymLogo(gym_id=gym.id)
        db.add(row)
    row.mime, row.data = mime, data
    db.commit()
    return {"ok": True}

@router.get("/gym/logo")
def get_logo(usr: User = Depends(cur), db=Depends(get_db)):
    row = usr.gym_id and db.scalar(select(GymLogo).where(GymLogo.gym_id == usr.gym_id))
    if not row:
        raise HTTPException(404, "No logo")
    return Response(row.data, media_type=row.mime, headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})
