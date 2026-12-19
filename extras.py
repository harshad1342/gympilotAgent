import os,io,re,csv,json,hmac,base64,struct,hashlib,secrets,time,datetime as dt,requests
from pydantic import BaseModel,Field
from fastapi import APIRouter,Depends,File,Form,HTTPException,Request,UploadFile
from fastapi.responses import FileResponse,Response
from sqlalchemy import delete,func,select,or_,update
from app import owner,master,platform_owner,PLANS,PLATFORM_ROLES,IST,add_months,today,now,phone_of,sign,send_wa,mask,queue,wa_post,notify,hp,throttle,cur,SECRET,site_url,date_range
from gympilot_core import daily_report, reminders, runtime
from gympilot_core.audit import record_audit
from gympilot_core.database import get_db,SL
from gympilot_core.models import User,Gym,Member,Payment,Attendance,Job,StaffPerm,PlatformStaffPerm,Notif,Qr,Otp,SubPlan,GymSub,Branch,MemberBranch,ResetTok,UserMfa,EV,MReport,GymWA,GymMail,OwnerWaReport,SupportTicket,SupportTicketMessage,GymProfile,AnnualPlanPrice,SubscriptionPayment,AuditLog,GymMemberTicket,GymMemberTicketMessage,IntegrationEvent,DailyReport,GymPhoto
from gympilot_core.schemas import PlanCreate,PlanUpdate,SubscriptionActivation,GymActivation,PlanRequest,SubscriptionCheckout,MemberImport,PhoneInput,OtpVerification,ScanApproval,SupportTicketCreate,SupportTicketReply,SupportTicketUpdate,GymMemberTicketCreate,GymMemberTicketReply,GymMemberTicketStatus,StaffCreate,PlatformStaffCreate,BranchCreate,BranchAssignment,PasswordResetRequest,PasswordReset,MemberOtpRequest,MemberOtpVerify,MfaCode,EmailVerification,AssistantQuestion,MonthlyReportRequest,WhatsAppConfig,ReportMailConfig,GymProfileUpdate
router=APIRouter();pages=APIRouter();ST=os.path.join(os.path.dirname(__file__),"static");_h={}
def otp_mock():
    """OTPs are echoed to the browser only in local development (SQLite) or when explicitly enabled."""
    return os.getenv("OTP_MOCK","1" if (os.getenv("DATABASE_URL") or "sqlite").startswith("sqlite") else "0")=="1"
def rl(k,n,sec):
    t=time.time();l=[x for x in _h.get(k,[]) if t-x<sec]
    if len(l)>=n:raise HTTPException(429,"Too many attempts, try later")
    l.append(t);_h[k]=l
def new_member(db,gid,name,ph,plan,amt,cw,cc,jd=None):
    g=db.scalar(select(Gym).where(Gym.id==gid).with_for_update());g.seq+=1;jd=jd or today()
    m=Member(gym_id=gid,code=f"MEM-{g.public_id}-{g.seq:05d}",name=name,phone=ph,plan=plan,amount=amt,join_date=jd,expiry=add_months(jd,PLANS[plan]),consent_wa=cw,consent_call=cc)
    db.add(m);db.flush();queue(db,g,m,"WELCOME",f"Welcome to {g.name}, {name.split()[0]}! Your membership is valid till {m.expiry}.")
    if amt:db.add(Payment(gym_id=gid,member_id=m.id,amount=amt,paid_on=jd,method="cash"))
    return m
PLAN_MONTHS={"monthly":1,"yearly":12}   # a plan is sold for exactly one billing cycle
def seed_plans(db):
    """Default plans (editable by the platform admin) so a new install has something to sell:
    one Monthly plan and one Yearly plan."""
    if db.scalar(select(SubPlan.id)):return
    for name,cycle,price in(("Monthly","monthly",999),("Yearly","yearly",9990)):   # unlimited members on both
        db.add(SubPlan(name=name,price=price,member_limit=0,billing_cycle=cycle))
    db.commit()
def convert_plans_to_cycles(db):
    """v9 clean-up (idempotent). Older plans carried a monthly price AND an optional yearly price.
    A plan that has a yearly price becomes a YEARLY plan priced at that yearly amount; a plan without one stays MONTHLY.
    The old values are written to the audit log. Returns how many plans were converted."""
    n=0
    for ap in list(db.scalars(select(AnnualPlanPrice))):
        plan=db.get(SubPlan,ap.plan_id)
        if plan and ap.price>0:
            before={"monthly_price":plan.price,"yearly_price":ap.price,"billing_cycle":plan.billing_cycle or "monthly"}
            plan.billing_cycle="yearly";plan.price=ap.price;n+=1
            record_audit(db,actor_role="SYSTEM",action="PLAN_CONVERTED",entity="subscription_plan",entity_id=plan.id,before=before,
                         after={"name":plan.name,"billing_cycle":"yearly","price":plan.price})
        db.delete(ap)
    db.commit();return n
# ---- subscriptions (v8: no free trial, unlimited members) ----
# A gym has a GymSub row only after a plan was paid for (or granted by the platform owner). No row = "NO_PLAN":
# the workspace stays frozen until the first plan is bought. Plans differ by price only; there is no member limit.
# status: NO_PLAN (never bought), ACTIVE (ends today or later), EXPIRED (ended; platform frozen, data kept).
RENEWAL_BANNER_DAYS=6   # owners see a renewal banner every day from 6 days before the plan ends until it ends
FROZEN_MESSAGE="This gym's GymPilot access is paused because its plan has expired. Please ask the gym to renew."
def sub_of(db,gid,create=False):
    """The gym's subscription row. Without one a transient, already-ended NO_PLAN record is returned (not saved)."""
    s=db.scalar(select(GymSub).where(GymSub.gym_id==gid))
    if s:return s
    s=GymSub(gym_id=gid,plan_id=None,ends=today()-dt.timedelta(days=1))
    if create:db.add(s);db.flush()
    return s
def plan_state(db,gid):
    """(subscription, status, days_left). days_left is negative once the plan has ended."""
    s=sub_of(db,gid);left=(s.ends-today()).days
    return s,("NO_PLAN" if not s.plan_id else "ACTIVE" if left>=0 else "EXPIRED"),left
def gym_frozen(db,gid):return plan_state(db,gid)[1]!="ACTIVE"
def require_active_plan(db,g):
    if gym_frozen(db,g.id):raise HTTPException(402,"PLAN_EXPIRED")
def purge_free_trials(db):
    """Idempotent clean-up for the v8 business rules. Returns (trial rows deleted, plans made unlimited)."""
    trials=db.execute(delete(GymSub).where(GymSub.plan_id.is_(None))).rowcount or 0
    limited=db.execute(update(SubPlan).where(SubPlan.member_limit!=0).values(member_limit=0)).rowcount or 0
    db.commit();return trials,limited
def activate(db,gid,pid,months):
    s=sub_of(db,gid,create=True)
    base=max(s.ends,today()) if s.plan_id else today()   # a legacy trial end date is never carried into a paid term
    s.plan_id=pid;s.ends=add_months(base,months)
def plan_view(db,x):
    cycle=x.billing_cycle or "monthly";months=PLAN_MONTHS.get(cycle,1)
    return {"id":x.id,"name":x.name,"billing_cycle":cycle,"price":x.price,"months":months,"per_month":round(x.price/months),
            "monthly_price":x.price if cycle=="monthly" else 0,"yearly_price":x.price if cycle=="yearly" else 0,   # kept for older clients
            "unlimited_members":True}
def plan_list(db):return db.scalars(select(SubPlan).order_by(SubPlan.billing_cycle,SubPlan.price,SubPlan.id))   # monthly first
@router.get("/subscription")
def mysub(start_date:dt.date|None=None,end_date:dt.date|None=None,g=Depends(owner),db=Depends(get_db),req:Request=None):
    s,status,left=plan_state(db,g.id);p=db.get(SubPlan,s.plan_id) if s.plan_id else None
    latest=db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.gym_id==g.id).order_by(SubscriptionPayment.id.desc()))
    start,end=date_range(start_date,end_date);conditions=[SubscriptionPayment.gym_id==g.id]
    if start:conditions.append(SubscriptionPayment.created_at>=dt.datetime.combine(start,dt.time.min)-IST)
    if end:conditions.append(SubscriptionPayment.created_at<dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST)
    payments=list(db.scalars(select(SubscriptionPayment).where(*conditions).order_by(SubscriptionPayment.id.desc()).limit(100)))
    return {"gym":g.name,"public_id":g.public_id,"plan":p.name if p else "No plan","status":status,"locked":status!="ACTIVE","ends":str(s.ends) if s.plan_id else "",
      "unlimited_members":True,"used":db.query(Member).filter(Member.gym_id==g.id).count(),"razorpay_enabled":payment_mode(req)!="off","payment_mode":payment_mode(req),
      "latest_payment":{"status":latest.status,"billing_cycle":latest.billing_cycle,"created_at":latest.created_at.isoformat()} if latest else None,
      "days_left":left if s.plan_id else None,"banner_days":RENEWAL_BANNER_DAYS,"support_contact":os.getenv("SUPPORT_CONTACT",""),
      "payments":[{"status":x.status,"billing_cycle":x.billing_cycle,"amount":x.amount_paise//100,
                   "created_at":x.created_at.isoformat()} for x in payments],
      "plans":[plan_view(db,x) for x in plan_list(db)],"plan_cycle":(p.billing_cycle or "monthly") if p else ""}
@router.post("/admin/plans")
def newplan(b:PlanCreate,usr=Depends(master),db=Depends(get_db)):
    name=b.name.strip()
    if not name:raise HTTPException(400,"Plan name is required")
    if db.scalar(select(SubPlan.id).where(SubPlan.billing_cycle==b.billing_cycle)):
        raise HTTPException(409,f"A {b.billing_cycle} plan already exists. GymPilot sells one monthly and one yearly plan: edit the existing one.")
    plan=SubPlan(name=name,price=b.price,member_limit=0,billing_cycle=b.billing_cycle);db.add(plan);db.flush()   # member_limit 0 = unlimited (legacy column)
    record_audit(db,actor=usr,action="PLAN_CREATED",entity="subscription_plan",entity_id=plan.id,
                 after={"name":plan.name,"billing_cycle":plan.billing_cycle,"price":plan.price})
    db.commit();return plan_view(db,plan)
@router.put("/admin/plans/{pid}")
def update_plan(pid:int,b:PlanUpdate,usr=Depends(master),db=Depends(get_db)):
    plan=db.get(SubPlan,pid)
    if not plan:raise HTTPException(404,"Plan not found")
    name=b.name.strip()
    if not name:raise HTTPException(400,"Plan name is required")
    before={"name":plan.name,"price":plan.price};plan.name=name;plan.price=b.price
    after={"name":plan.name,"price":plan.price}
    if before!=after:
        record_audit(db,actor=usr,action="PLAN_UPDATED",entity="subscription_plan",entity_id=pid,before=before,after={**after,"billing_cycle":plan.billing_cycle})
    db.commit();return plan_view(db,plan)
@router.get("/admin/plans")
def plans(_=Depends(master),db=Depends(get_db)):return [plan_view(db,x) for x in plan_list(db)]

@router.post("/admin/staff")
def create_platform_staff(b:PlatformStaffCreate,usr=Depends(platform_owner),db=Depends(get_db)):
    email=b.email.strip().lower()
    if "@" not in email or any(char.isspace() for char in email):raise HTTPException(400,"Enter a valid email address")
    if db.scalar(select(User.id).where(User.email==email)):raise HTTPException(409,"Email already has an account")
    staff=User(email=email,pw=hp(b.password),role="MASTER_STAFF");db.add(staff);db.flush()
    permissions=sorted(PLATFORM_ROLES[b.role])
    db.add(PlatformStaffPerm(user_id=staff.id,role=b.role,perms=",".join(permissions)))
    record_audit(db,actor=usr,action="PLATFORM_STAFF_CREATED",entity="platform_staff",entity_id=staff.id,
                 after={"email":email,"role":b.role,"permissions":permissions})
    db.commit()
    return {"id":staff.id,"email":email,"role":b.role,"permissions":permissions}

@router.get("/admin/staff")
def platform_staff_list(_=Depends(platform_owner),db=Depends(get_db)):
    rows=db.execute(select(User,PlatformStaffPerm).join(
        PlatformStaffPerm,PlatformStaffPerm.user_id==User.id
    ).where(User.role=="MASTER_STAFF").order_by(User.email))
    return [{"id":user.id,"email":user.email,"role":access.role,"permissions":access.perms.split(",")}
            for user,access in rows]

@router.delete("/admin/staff/{uid}")
def delete_platform_staff(uid:int,usr=Depends(platform_owner),db=Depends(get_db)):
    staff=db.get(User,uid)
    access=db.scalar(select(PlatformStaffPerm).where(PlatformStaffPerm.user_id==uid))
    if not staff or staff.role!="MASTER_STAFF" or not access:raise HTTPException(404,"Platform staff account not found")
    record_audit(db,actor=usr,action="PLATFORM_STAFF_DELETED",entity="platform_staff",entity_id=staff.id,
                 before={"email":staff.email,"role":access.role,"permissions":access.perms.split(",")})
    db.delete(access);db.delete(staff);db.commit()
    return {"ok":True}

def resolve_gym(db,ref):
    """The gym for a public Gym ID. 'GYM-10003', 'gym 10003' and a bare '10003' all mean GYM-10003.
    The internal database row number is deliberately NOT accepted."""
    raw=(ref or "").strip();t=re.sub(r"[\s_]+","-",raw.upper())
    if t.isdigit():t="GYM-"+t
    t=re.sub(r"^GYM-?(\d+)$",r"GYM-\1",t)
    gym=db.scalar(select(Gym).where(Gym.public_id==t))
    if not gym:raise HTTPException(404,f"No gym found with ID {raw or '(empty)'}. Enter the Gym ID shown on the gym's profile, for example GYM-10003.")
    return gym
def grant_plan(db,usr,gym,plan,months=None):
    """Activate or extend a gym's plan by hand. Default length is the plan's own period (1 month or 12 months)."""
    months=months or PLAN_MONTHS.get(plan.billing_cycle or "monthly",1)
    old=db.scalar(select(GymSub).where(GymSub.gym_id==gym.id))
    before={"plan_id":old.plan_id,"ends":str(old.ends)} if old else {}
    activate(db,gym.id,plan.id,months)
    sub=db.scalar(select(GymSub).where(GymSub.gym_id==gym.id))
    record_audit(db,actor=usr,gym_id=gym.id,action="SUBSCRIPTION_ACTIVATED",entity="gym_subscription",entity_id=sub.id,
                 before=before,after={"plan_id":sub.plan_id,"ends":str(sub.ends),"months":months,"public_id":gym.public_id})
    db.commit()
    return {"ok":True,"gym":gym.name,"public_id":gym.public_id,"plan":plan.name,"billing_cycle":plan.billing_cycle or "monthly","months":months,"ends":str(sub.ends)}
@router.post("/admin/subscribe")
def subscribe_by_gym_id(b:GymActivation,usr=Depends(master),db=Depends(get_db)):
    gym=resolve_gym(db,b.gym_id);plan=db.get(SubPlan,b.plan_id)
    if not plan:raise HTTPException(404,"Plan not found")
    return grant_plan(db,usr,gym,plan,b.months)
@router.post("/admin/gyms/{gid}/subscribe")
def subscribe(gid:int,b:SubscriptionActivation,usr=Depends(master),db=Depends(get_db)):
    plan=db.get(SubPlan,b.plan_id);gym=db.get(Gym,gid)
    if not plan or not gym:raise HTTPException(404)
    return grant_plan(db,usr,gym,plan,b.months)
RZP="https://api.razorpay.com/v1"
def payment_mode(req):
    """'simulated' on a local/dev run (no real money moves, whatever keys are set), 'razorpay' when deployed with keys, else 'off'."""
    if runtime.is_local(req):return "simulated"
    return "razorpay" if os.getenv("RAZORPAY_KEY_ID") and os.getenv("RAZORPAY_KEY_SECRET") else "off"
def rzp_keys():
    k,sec=os.getenv("RAZORPAY_KEY_ID",""),os.getenv("RAZORPAY_KEY_SECRET","")
    if not k or not sec:raise HTTPException(503,"Razorpay checkout is not configured")
    return k,sec
def rzp_call(method,path,**kw):
    k,sec=rzp_keys()
    try:
        r=requests.request(method,RZP+path,auth=(k,sec),timeout=20,**kw);r.raise_for_status();return r.json()
    except (requests.RequestException,ValueError):return None
def settle(db,payment,rzp_payment_id,amount_paise):
    """Mark one subscription payment PAID exactly once and extend the term. False when it must not be applied."""
    if amount_paise!=payment.amount_paise:
        record_audit(db,actor_role="SYSTEM",gym_id=payment.gym_id,action="SUBSCRIPTION_PAYMENT_AMOUNT_MISMATCH",entity="subscription_payment",entity_id=payment.id,after={"expected":payment.amount_paise,"received":amount_paise})
        db.commit();return False
    claimed=db.execute(update(SubscriptionPayment).where(SubscriptionPayment.id==payment.id,SubscriptionPayment.status!="PAID")
        .values(status="PAID",gateway_payment_id=rzp_payment_id or "",paid_at=now())).rowcount
    if not claimed:db.rollback();return True   # already settled by the other path (browser verify or webhook)
    activate(db,payment.gym_id,payment.plan_id,payment.months)
    record_audit(db,actor_role="SYSTEM",gym_id=payment.gym_id,action="SUBSCRIPTION_PAYMENT_CAPTURED",entity="subscription_payment",entity_id=payment.id,
                 after={"plan_id":payment.plan_id,"cycle":payment.billing_cycle,"amount_paise":payment.amount_paise})
    notify(db,payment.gym_id,"Payment received. Your GymPilot plan is active.","INFO")
    db.commit();return True
@router.post("/subscription/checkout")
def subscription_checkout(b:SubscriptionCheckout,g=Depends(owner),usr=Depends(cur),db=Depends(get_db),req:Request=None):
    """Create a Razorpay order for Standard Checkout (UPI apps, cards, netbanking, wallets).
    In local mode no order is created at Razorpay: a simulated payment is returned instead."""
    mode=payment_mode(req)
    key_id=rzp_keys()[0] if mode=="razorpay" else ""
    if mode=="off":rzp_keys()
    plan=db.get(SubPlan,b.plan_id)
    if not plan:raise HTTPException(404,"Subscription plan not found")
    cycle=plan.billing_cycle or "monthly"   # the plan decides its own cycle: nothing else is asked
    if b.billing_cycle and b.billing_cycle!=cycle:raise HTTPException(400,f"{plan.name} is a {cycle} plan")
    price=plan.price
    if price<1:raise HTTPException(400,"This plan has no price yet")
    months=PLAN_MONTHS[cycle]
    reference=secrets.token_urlsafe(18)
    payment=SubscriptionPayment(gym_id=g.id,plan_id=plan.id,billing_cycle=cycle,months=months,amount_paise=price*100,reference_id=reference)
    db.add(payment);db.flush()
    order={"id":"sim_"+reference} if mode=="simulated" else rzp_call("POST","/orders",json={"amount":price*100,"currency":"INR","receipt":reference,
        "notes":{"gym_id":str(g.id),"plan_id":str(plan.id),"subscription_payment_id":str(payment.id)}})
    if not order or not order.get("id"):
        payment.status="FAILED";db.commit()
        raise HTTPException(502,"Razorpay could not start the payment. Try again shortly.")
    payment.gateway_order_id=order["id"];payment.status="PENDING"
    profile=db.scalar(select(GymProfile).where(GymProfile.gym_id==g.id))
    record_audit(db,actor=usr,gym_id=g.id,action="SUBSCRIPTION_CHECKOUT_CREATED",entity="subscription_payment",entity_id=payment.id,after={"plan":plan.name,"cycle":cycle,"amount":price})
    db.commit()
    return {"mode":mode,"payment_id":payment.id,"key_id":key_id,"order_id":order["id"],"amount":price*100,"currency":"INR",
            "description":f"GymPilot {plan.name} ({cycle})",
            "prefill":{"name":(profile.owner_name if profile and profile.owner_name else g.name),"email":usr.email,
                       **({"contact":profile.contact_phone} if profile and profile.contact_phone else {})}}
@router.post("/subscription/request")
def request_plan(b:PlanRequest,g=Depends(owner),usr=Depends(cur),db=Depends(get_db)):
    """Used when online payment is not switched on: tells the GymPilot team which plan the gym wants.
    It becomes a support ticket the platform team can see (works while the gym is frozen)."""
    plan=db.get(SubPlan,b.plan_id)
    if not plan:raise HTTPException(404,"Plan not found")
    cycle=plan.billing_cycle or "monthly"
    subject=f"Plan request: {plan.name} ({cycle}, Rs {plan.price})"[:160]
    ticket=db.scalar(select(SupportTicket).where(SupportTicket.gym_id==g.id,SupportTicket.subject==subject,SupportTicket.status.in_(("OPEN","IN_PROGRESS"))))
    if not ticket:
        ticket=SupportTicket(gym_id=g.id,subject=subject,priority="HIGH",description=(
            f"{g.name} ({g.public_id}) wants the {plan.name} plan ({cycle}, Rs {plan.price}). Online payment is not enabled, so please contact "
            f"{usr.email} to collect payment, then activate it in Plans > Activate a plan manually using Gym ID {g.public_id}."))
        db.add(ticket);db.flush()
        record_audit(db,actor=usr,gym_id=g.id,action="PLAN_REQUESTED",entity="support_ticket",entity_id=ticket.id,after={"plan_id":plan.id,"cycle":cycle})
        db.commit();return {"ok":True,"already_requested":False,"ticket_id":ticket.id}
    return {"ok":True,"already_requested":True,"ticket_id":ticket.id}
class PaymentConfirm(BaseModel):
    razorpay_order_id:str=Field(max_length=64);razorpay_payment_id:str=Field(max_length=64);razorpay_signature:str=Field(max_length=128)
@router.post("/subscription/verify")
def subscription_verify(b:PaymentConfirm,g=Depends(owner),db=Depends(get_db)):
    """Called by the browser after Checkout. The signature proves Razorpay issued this payment for this order."""
    _,secret=rzp_keys()
    good=hmac.new(secret.encode(),f"{b.razorpay_order_id}|{b.razorpay_payment_id}".encode(),hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good,b.razorpay_signature):raise HTTPException(400,"Payment signature is invalid")
    payment=db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.gateway_order_id==b.razorpay_order_id,SubscriptionPayment.gym_id==g.id))
    if not payment:raise HTTPException(404,"Payment not found")
    if payment.status=="PAID":return {"status":"PAID"}
    info=rzp_call("GET","/payments/"+b.razorpay_payment_id)
    if not info or info.get("order_id")!=b.razorpay_order_id:return {"status":"PENDING"}   # webhook will finish it
    if info.get("status")=="captured":return {"status":"PAID" if settle(db,payment,info["id"],info.get("amount")) else "REVIEW"}
    return {"status":"FAILED" if info.get("status")=="failed" else "PENDING"}
class SimulatedPayment(BaseModel):
    payment_id:int;outcome:str=Field(pattern="^(success|failure)$")
@router.post("/subscription/simulate")
def subscription_simulate(b:SimulatedPayment,g=Depends(owner),db=Depends(get_db),req:Request=None):
    """Local testing only: pretend the payment succeeded or failed. Refused on a deployed server."""
    if payment_mode(req)!="simulated":raise HTTPException(403,"Simulated payments are only available when running locally")
    payment=db.get(SubscriptionPayment,b.payment_id)
    if not payment or payment.gym_id!=g.id or not (payment.gateway_order_id or "").startswith("sim_"):raise HTTPException(404,"Payment not found")
    if payment.status=="PAID":return {"status":"PAID"}
    if b.outcome=="failure":
        payment.status="FAILED";db.commit();return {"status":"FAILED"}
    return {"status":"PAID" if settle(db,payment,"sim_pay_"+secrets.token_hex(6),payment.amount_paise) else "REVIEW"}
@router.get("/subscription/payments/{pid}")
def subscription_payment_status(pid:int,g=Depends(owner),db=Depends(get_db)):
    p=db.get(SubscriptionPayment,pid)
    if not p or p.gym_id!=g.id:raise HTTPException(404)
    return {"status":p.status,"ends":str(sub_of(db,g.id).ends)}
@router.post("/razorpay/webhook")
async def rzp(req:Request,db=Depends(get_db)):
    body=await req.body();sec=os.getenv("RAZORPAY_WEBHOOK_SECRET","")
    if not sec or not hmac.compare_digest(hmac.new(sec.encode(),body,hashlib.sha256).hexdigest(),req.headers.get("x-razorpay-signature","")):raise HTTPException(400,"Bad signature")
    try:e=json.loads(body)
    except json.JSONDecodeError:raise HTTPException(400,"Invalid webhook payload")
    event=e.get("event");payload=e.get("payload",{})
    payment_obj=payload.get("payment",{}).get("entity",{})
    link_obj=payload.get("payment_link",{}).get("entity",{});order_obj=payload.get("order",{}).get("entity",{})
    link_id=link_obj.get("id") or payment_obj.get("payment_link_id")
    order_id=order_obj.get("id") or payment_obj.get("order_id")
    payment=None
    if link_id:payment=db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.gateway_link_id==link_id))
    if not payment and order_id:payment=db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.gateway_order_id==order_id))
    if payment and event in ("payment_link.paid","payment.captured","order.paid"):
        amount=payment_obj.get("amount") if payment_obj.get("amount") is not None else order_obj.get("amount_paid")
        if amount is not None:settle(db,payment,payment_obj.get("id",""),amount)
    elif payment and payment.gateway_link_id and event in ("payment.failed","payment_link.cancelled") and payment.status in ("CREATING","PENDING"):
        payment.status="FAILED"   # an order stays payable after a failed attempt, so only legacy links fail here
        record_audit(db,actor_role="SYSTEM",gym_id=payment.gym_id,action="SUBSCRIPTION_PAYMENT_FAILED",entity="subscription_payment",entity_id=payment.id,after={"cycle":payment.billing_cycle})
        db.commit()
    return {"ok":True}
def renewal_text(status,left,ends):
    if status=="EXPIRED":return f"Your GymPilot plan ended on {ends}. The platform is frozen for your gym, staff and members. Your data is safe. Renew in Billing to unlock it."
    if left==0:return f"Your GymPilot plan ends today ({ends}). Renew in Billing now: the platform freezes after today."
    return f"Your GymPilot plan ends in {left} day{'s' if left>1 else ''} ({ends}). Renew in Billing to avoid a freeze."
def subscription_reminders(db,g):
    """Tell the owner once a day (in-app alert plus e-mail when SMTP is set) from 6 days before the plan ends,
    and once when it has ended. The text carries the date and the day count, so each message is stored once."""
    s,status,left=plan_state(db,g.id)
    if status=="NO_PLAN" or (status=="ACTIVE" and left>RENEWAL_BANNER_DAYS):return
    text=renewal_text(status,left,s.ends)
    if db.scalar(select(Notif.id).where(Notif.gym_id==g.id,Notif.text==text)):return
    notify(db,g.id,text,"ALERT");db.commit()
    if os.getenv("PLAN_EMAIL_REMINDERS","1")=="1":
        try:
            to,_=daily_report.owner_email(db,g)
            if to:mail(to,"GymPilot plan "+("has ended" if status=="EXPIRED" else "ends soon"),f"{g.name}: {text}\n\n{runtime.mail_base_url()}/billing")
        except Exception as e:print("plan reminder mail",g.id,e)

@router.get("/profile")
def gym_profile(g=Depends(owner),usr=Depends(cur),db=Depends(get_db)):
    profile=db.scalar(select(GymProfile).where(GymProfile.gym_id==g.id))
    fields=("owner_name","contact_phone","contact_email","address","city","state","postal_code","website","opening_hours")
    values={key:getattr(profile,key,"") if profile else "" for key in fields}
    return {"gym_id":g.id,"public_id":g.public_id,"owner_email":usr.email,"name":g.name,**values}

@router.put("/profile")
def update_gym_profile(b:GymProfileUpdate,g=Depends(owner),usr=Depends(cur),db=Depends(get_db)):
    data={key:value.strip() for key,value in b.model_dump().items()}
    if not data["name"]:raise HTTPException(400,"Gym name is required")
    if data["contact_email"] and "@" not in data["contact_email"]:raise HTTPException(400,"Enter a valid contact email")
    if data["website"] and not data["website"].startswith(("https://","http://")):
        raise HTTPException(400,"Website URL must start with http:// or https://")
    profile=db.scalar(select(GymProfile).where(GymProfile.gym_id==g.id))
    fields=("owner_name","contact_phone","contact_email","address","city","state","postal_code","website","opening_hours")
    before={"name":g.name,**{key:getattr(profile,key,"") if profile else "" for key in fields}}
    g.name=data.pop("name")
    if not profile:
        profile=GymProfile(gym_id=g.id);db.add(profile)
    for key,value in data.items():setattr(profile,key,value)
    after={"name":g.name,**{key:getattr(profile,key) for key in fields}}
    changed_before={key:value for key,value in before.items() if value!=after[key]}
    changed_after={key:after[key] for key in changed_before}
    if changed_after:
        record_audit(db,actor=usr,gym_id=g.id,action="GYM_PROFILE_UPDATED",entity="gym_profile",entity_id=g.id,
                     before=changed_before,after=changed_after)
    db.commit()
    return {"ok":True}

@router.get("/admin/audit")
def admin_audit(start_date:dt.date|None=None,end_date:dt.date|None=None,action:str="",q:str="",
                limit:int=100,offset:int=0,_=Depends(master),db=Depends(get_db)):
    start,end=date_range(start_date,end_date)
    limit=min(max(limit,1),200);offset=max(offset,0)
    conditions=[]
    if start:conditions.append(AuditLog.created_at>=dt.datetime.combine(start,dt.time.min)-IST)
    if end:conditions.append(AuditLog.created_at<dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST)
    if action.strip():conditions.append(AuditLog.action==action.strip())
    if q.strip():
        term=f"%{q.strip()}%"
        conditions.append(or_(AuditLog.action.ilike(term),AuditLog.entity.ilike(term),
                              User.email.ilike(term),Gym.name.ilike(term)))
    base=select(AuditLog).outerjoin(User,User.id==AuditLog.actor_user_id).outerjoin(Gym,Gym.id==AuditLog.gym_id).where(*conditions)
    total=db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows=db.execute(
        select(AuditLog,User.email,Gym.name)
        .outerjoin(User,User.id==AuditLog.actor_user_id)
        .outerjoin(Gym,Gym.id==AuditLog.gym_id)
        .where(*conditions).order_by(AuditLog.created_at.desc(),AuditLog.id.desc())
        .limit(limit).offset(offset)
    )
    logs=[{"id":entry.id,"actor":email or entry.actor_role,"actor_role":entry.actor_role,"gym":gym_name or "",
           "action":entry.action,"entity":entry.entity,"entity_id":entry.entity_id,
           "before":json.loads(entry.before_json),"after":json.loads(entry.after_json),
           "created_at":entry.created_at.isoformat()} for entry,email,gym_name in rows]
    return {"logs":logs,"total":total,"limit":limit,"offset":offset,
            "start_date":str(start) if start else "","end_date":str(end) if end else ""}

def admin_window(start_date,end_date):
    end=end_date or today();start=start_date or end-dt.timedelta(days=29)
    if start>end:raise HTTPException(400,"Start date must be on or before end date")
    if (end-start).days>3660:raise HTTPException(400,"Date range cannot exceed 10 years")
    return start,end

def admin_periods(start,end):
    if (end-start).days<=90:
        days=[start+dt.timedelta(days=i) for i in range((end-start).days+1)]
        return days,lambda day:day,lambda day:day.strftime("%d %b")
    months=[];month=start.replace(day=1)
    while month<=end:
        months.append(month);month=add_months(month,1)
    return months,lambda day:day.replace(day=1),lambda day:day.strftime("%b %Y")

@router.get("/admin/analytics")
def admin_analytics(start_date:dt.date|None=None,end_date:dt.date|None=None,_=Depends(master),db=Depends(get_db)):
    start,end=admin_window(start_date,end_date)
    start_at=dt.datetime.combine(start,dt.time.min)-IST;end_at=dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST
    gyms=list(db.scalars(select(Gym)))
    all_members=list(db.scalars(select(Member)))
    members=list(db.scalars(select(Member).where(Member.join_date>=start,Member.join_date<=end)))
    payments=list(db.scalars(select(Payment).where(Payment.paid_on>=start,Payment.paid_on<=end)))
    attendance=list(db.scalars(select(Attendance).where(Attendance.day>=start,Attendance.day<=end)))
    tickets=list(db.scalars(select(SupportTicket).where(SupportTicket.created_at>=start_at,SupportTicket.created_at<end_at)))
    member_tickets=list(db.scalars(select(GymMemberTicket).where(GymMemberTicket.created_at>=start_at,GymMemberTicket.created_at<end_at)))
    registrations=list(db.scalars(select(AuditLog).where(AuditLog.action=="GYM_REGISTERED",AuditLog.created_at>=start_at,AuditLog.created_at<end_at)))
    jobs=list(db.scalars(select(Job).where(Job.created>=start_at,Job.created<end_at,Job.status=="FAILED")))

    buckets,key_for,label_for=admin_periods(start,end)
    values={key:{kind:0 for kind in("revenue","members","attendance","gyms","tickets")} for key in buckets}
    for payment in payments:values[key_for(payment.paid_on)]["revenue"]+=payment.amount
    for member in members:values[key_for(member.join_date)]["members"]+=1
    for visit in attendance:values[key_for(visit.day)]["attendance"]+=1
    for registration in registrations:values[key_for((registration.created_at+IST).date())]["gyms"]+=1
    for ticket in tickets+member_tickets:values[key_for((ticket.created_at+IST).date())]["tickets"]+=1
    names={gym.id:gym.name for gym in gyms};revenue_by_gym={}
    for payment in payments:revenue_by_gym[payment.gym_id]=revenue_by_gym.get(payment.gym_id,0)+payment.amount
    today_value=today()
    gym_status={"Active":sum(not gym.suspended for gym in gyms),"Suspended":sum(gym.suspended for gym in gyms)}
    member_status={"Active":sum(member.expiry>=today_value for member in all_members),
                   "Expired":sum(member.expiry<today_value for member in all_members)}
    ticket_status={}
    for ticket in tickets+member_tickets:ticket_status[ticket.status]=ticket_status.get(ticket.status,0)+1
    return {
        "start_date":str(start),"end_date":str(end),
        "total_gyms":len(gyms),"new_gyms":len(registrations),
        "total_members":len(all_members),"new_members":len(members),
        "active_members":member_status["Active"],"expired_members":member_status["Expired"],
        "revenue":sum(payment.amount for payment in payments),"checkins":len(attendance),
        "tickets":len(tickets)+len(member_tickets),"open_tickets":sum(t.status not in("RESOLVED","CLOSED") for t in tickets+member_tickets),
        "failed_jobs":len(jobs),"gym_status":gym_status,"member_status":member_status,"ticket_status":ticket_status,
        "series":{"labels":[label_for(bucket) for bucket in buckets],
                  **{kind:[values[bucket][kind] for bucket in buckets] for kind in("revenue","members","attendance","gyms","tickets")}},
        "top_gyms":[{"id":gid,"name":names.get(gid,""),"revenue":amount} for gid,amount in
                    sorted(revenue_by_gym.items(),key=lambda item:item[1],reverse=True)[:10]],
    }

@router.get("/admin/export.xlsx")
def admin_export(start_date:dt.date|None=None,end_date:dt.date|None=None,_=Depends(master),db=Depends(get_db)):
    start,end=admin_window(start_date,end_date)
    start_at=dt.datetime.combine(start,dt.time.min)-IST;end_at=dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill
    def safe_cell(value):
        if isinstance(value,str) and value.lstrip().startswith(("=","+","-","@")):
            return "'"+value
        return value
    wb=Workbook();summary=wb.active;summary.title="Summary"
    summary.append(["GymPilot platform export"]);summary.append(["Date range",str(start),str(end)])
    for cell in summary[1]:cell.font=Font(bold=True,size=14,color="FFFFFF");cell.fill=PatternFill("solid",fgColor="0C4945")
    summary.append(["Generated at",now().isoformat()])
    sheets={
        "Gyms":(["Gym ID","Public ID","Gym","Owner email","Contact phone","City","State","Suspended"],[]),
        "Members":(["Gym","Member ID","Name","Phone","Plan","Joined","Expires"],[]),
        "Payments":(["Gym","Member ID","Member","Amount","Method","UPI app","Payer UPI ID","UPI transaction ID","Paid on"],[]),
        "Attendance":(["Gym","Member ID","Member","Check-in date"],[]),
        "Automations":(["Gym","Job ID","Member code","Member","Channel","Purpose","Status","Provider","Attempts","Error","Run at","Created"],[]),
        "Events":(["Gym","Event ID","Event","Member ID","Member","Phone","Detail","Occurred at"],[]),
        "Platform tickets":(["Gym","Ticket ID","Subject","Status","Priority","Created"],[]),
        "Member tickets":(["Gym","Ticket ID","Member","Subject","Status","Created"],[]),
    }
    gyms=list(db.scalars(select(Gym).order_by(Gym.id)))
    gym_map={gym.id:gym for gym in gyms}
    for gym in gyms:
        user=db.scalar(select(User.email).where(User.gym_id==gym.id,User.role=="OWNER"))
        profile=db.scalar(select(GymProfile).where(GymProfile.gym_id==gym.id))
        sheets["Gyms"][1].append([gym.id,gym.public_id,gym.name,user or "",profile.contact_phone if profile else "",
                                   profile.city if profile else "",profile.state if profile else "",gym.suspended])
    for member in db.scalars(select(Member).where(Member.join_date>=start,Member.join_date<=end).order_by(Member.join_date)):
        sheets["Members"][1].append([gym_map[member.gym_id].name,member.code,member.name,member.phone,member.plan,member.join_date,member.expiry])
    for payment,member,gym in db.execute(select(Payment,Member,Gym).join(Member,Member.id==Payment.member_id).join(Gym,Gym.id==Payment.gym_id).where(Payment.paid_on>=start,Payment.paid_on<=end).order_by(Payment.paid_on)):
        sheets["Payments"][1].append([gym.name,member.code,member.name,payment.amount,payment.method,
                                      payment.upi_app,payment.upi_id,payment.transaction_id,payment.paid_on])
    for visit,member,gym in db.execute(select(Attendance,Member,Gym).join(Member,Member.id==Attendance.member_id).join(Gym,Gym.id==Attendance.gym_id).where(Attendance.day>=start,Attendance.day<=end).order_by(Attendance.day)):
        sheets["Attendance"][1].append([gym.name,member.code,member.name,visit.day])
    for job,member,gym in db.execute(select(Job,Member,Gym).join(Member,Member.id==Job.member_id).join(Gym,Gym.id==Job.gym_id).where(Job.created>=start_at,Job.created<end_at).order_by(Job.created)):
        sheets["Automations"][1].append([gym.name,job.id,member.code,member.name,job.kind,job.purpose,job.status,job.provider,job.tries,job.error,job.run_at,job.created])
    for event,gym,member in db.execute(select(IntegrationEvent,Gym,Member).join(Gym,Gym.id==IntegrationEvent.gym_id).outerjoin(Member,Member.id==IntegrationEvent.member_id).where(IntegrationEvent.created_at>=start_at,IntegrationEvent.created_at<end_at).order_by(IntegrationEvent.created_at)):
        sheets["Events"][1].append([gym.name,event.event_id,event.event_type,event.member_id,member.name if member else event.member_name,event.phone,event.detail,event.created_at])
    for ticket,gym in db.execute(select(SupportTicket,Gym).join(Gym,Gym.id==SupportTicket.gym_id).where(SupportTicket.created_at>=start_at,SupportTicket.created_at<end_at)):
        sheets["Platform tickets"][1].append([gym.name,ticket.id,ticket.subject,ticket.status,ticket.priority,ticket.created_at])
    for ticket,member,gym in db.execute(select(GymMemberTicket,Member,Gym).join(Member,Member.id==GymMemberTicket.member_id).join(Gym,Gym.id==GymMemberTicket.gym_id).where(GymMemberTicket.created_at>=start_at,GymMemberTicket.created_at<end_at)):
        sheets["Member tickets"][1].append([gym.name,ticket.id,member.name,ticket.subject,ticket.status,ticket.created_at])
    for title,(headers,rows) in sheets.items():
        ws=wb.create_sheet(title);ws.append(headers)
        for cell in ws[1]:
            cell.font=Font(bold=True,color="FFFFFF");cell.fill=PatternFill("solid",fgColor="126B62")
        for row in rows:ws.append([safe_cell(value) for value in row])
        ws.freeze_panes="A2";ws.auto_filter.ref=ws.dimensions
        for column in ws.columns:
            letter=column[0].column_letter
            ws.column_dimensions[letter].width=min(max(max(len(str(cell.value or "")) for cell in column)+2,12),38)
    summary_rows=[
        ("Gym accounts",len(gyms)),
        ("Members in range",len(sheets["Members"][1])),
        ("Payments in range",len(sheets["Payments"][1])),
        ("Payment total",sum(row[3] for row in sheets["Payments"][1])),
        ("Check-ins in range",len(sheets["Attendance"][1])),
        ("Automation jobs in range",len(sheets["Automations"][1])),
        ("Integration events in range",len(sheets["Events"][1])),
        ("Platform tickets opened",len(sheets["Platform tickets"][1])),
        ("Member tickets opened",len(sheets["Member tickets"][1])),
    ]
    for label,value in summary_rows:summary.append([label,value])
    summary.column_dimensions["A"].width=24;summary.column_dimensions["B"].width=28;summary.column_dimensions["C"].width=28
    output=io.BytesIO();wb.save(output)
    return Response(output.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":f'attachment; filename="gympilot-platform-{start}-{end}.xlsx"'})

@router.get("/admin/gyms")
def admin_gyms(_=Depends(master),db=Depends(get_db)):
    gyms=list(db.scalars(select(Gym).order_by(Gym.name)))
    items=[]
    for gym in gyms:
        owner_email=db.scalar(select(User.email).where(User.gym_id==gym.id,User.role=="OWNER")) or ""
        subscription,plan_status,days_left=plan_state(db,gym.id)
        plan=db.get(SubPlan,subscription.plan_id) if subscription.plan_id else None
        items.append({"id":gym.id,"public_id":gym.public_id,"name":gym.name,"owner_email":owner_email,
                      "members":db.scalar(select(func.count()).select_from(Member).where(Member.gym_id==gym.id)) or 0,
                      "revenue":db.scalar(select(func.coalesce(func.sum(Payment.amount),0)).where(Payment.gym_id==gym.id)) or 0,
                      "suspended":gym.suspended,"plan":plan.name if plan else "No plan",
                      "plan_status":plan_status,"days_left":days_left if subscription.plan_id else None,
                      "ends":str(subscription.ends) if subscription.plan_id else ""})
    return items

@router.get("/admin/gyms/{gid}")
def admin_gym_detail(gid:int,_=Depends(master),db=Depends(get_db)):
    gym=db.get(Gym,gid)
    if not gym:raise HTTPException(404,"Gym not found")
    profile=db.scalar(select(GymProfile).where(GymProfile.gym_id==gid))
    subscription,plan_status,days_left=plan_state(db,gid)
    plan=db.get(SubPlan,subscription.plan_id) if subscription.plan_id else None
    members=list(db.scalars(select(Member).where(Member.gym_id==gid)))
    today_value=today();payments=db.scalars(select(Payment).where(Payment.gym_id==gid))
    visits=db.scalar(select(func.count()).select_from(Attendance).where(Attendance.gym_id==gid)) or 0
    photos=[{"id":p.id,"uploaded_at":(p.uploaded_at+IST).strftime("%d %b %Y, %I:%M %p"),"uploaded_by":p.uploaded_by,
             "file_name":p.file_name,"drive_url":p.drive_url,"is_current":p.is_current}
            for p in db.scalars(select(GymPhoto).where(GymPhoto.gym_id==gid).order_by(GymPhoto.id.desc()))]
    return {"id":gym.id,"public_id":gym.public_id,"name":gym.name,"suspended":gym.suspended,"photos":photos,
            "owners":[{"email":u.email,"role":u.role} for u in db.scalars(select(User).where(User.gym_id==gid,User.role=="OWNER"))],
            "profile":{"owner_name":profile.owner_name,"contact_phone":profile.contact_phone,"contact_email":profile.contact_email,
                       "address":profile.address,"city":profile.city,"state":profile.state,"postal_code":profile.postal_code,
                       "website":profile.website,"opening_hours":profile.opening_hours} if profile else {},
            "settings":{"whatsapp_enabled":gym.wa_on,"calls_enabled":gym.call_on,"automations_paused":gym.paused,
                        "quiet_hours":[gym.q_start,gym.q_end],"inactive_days":gym.inactive_days},
            "subscription":{"plan":plan.name if plan else "No plan","ends":str(subscription.ends) if subscription.plan_id else "",
                           "status":plan_status,"days_left":days_left if subscription.plan_id else None},
            "billing":[{"id":x.id,"plan":(db.get(SubPlan,x.plan_id).name if db.get(SubPlan,x.plan_id) else ""),"cycle":x.billing_cycle,
                        "amount":x.amount_paise//100,"status":x.status,"created_at":(x.created_at+IST).strftime("%d %b %Y, %I:%M %p"),
                        "paid_at":(x.paid_at+IST).strftime("%d %b %Y, %I:%M %p") if x.paid_at else ""}
                       for x in db.scalars(select(SubscriptionPayment).where(SubscriptionPayment.gym_id==gid).order_by(SubscriptionPayment.id.desc()).limit(50))],
            "metrics":{"members":len(members),"active_members":sum(m.expiry>=today_value for m in members),
                       "expired_members":sum(m.expiry<today_value for m in members),
                       "revenue":sum(p.amount for p in payments),"checkins":visits,
                       "member_tickets":db.scalar(select(func.count()).select_from(GymMemberTicket).where(GymMemberTicket.gym_id==gid)) or 0},
            "whatsapp":{"gym_number_configured":db.scalar(select(func.count()).select_from(GymWA).where(GymWA.gym_id==gid))>0},
            "branches":[{"id":branch.id,"name":branch.name,"address":branch.address} for branch in db.scalars(select(Branch).where(Branch.gym_id==gid))]}

@router.post("/import")
def imp(b:MemberImport,g=Depends(owner),db=Depends(get_db)):
    ok,bad=preview_import(db,g,b.csv)
    if b.confirm and ok:
        require_active_plan(db,g)
        for n,ph,pl,jd,ex,am in ok:new_member(db,g.id,n,ph,pl,am,False,False,jd).expiry=ex
        db.commit()
    return {"valid":len(ok),"invalid":bad[:50],"imported":len(ok) if b.confirm else 0}

def preview_import(db,g,text):
    seen=set(db.scalars(select(Member.phone).where(Member.gym_id==g.id)));ok=[];bad=[]
    reader=csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or not {"name","phone"}.issubset({name.strip().lower() for name in reader.fieldnames if name}):
        raise HTTPException(400,"File must have a header row containing name and phone columns")
    for i,r in enumerate(reader,2):
        r={(k or "").strip().lower():(v or "").strip() for k,v in r.items()}
        try:
            ph=phone_of(r.get("phone",""));pl=r.get("plan") or "Monthly"
            assert r.get("name") and len(ph)==12 and pl in PLANS and ph not in seen
            jd=dt.date.fromisoformat(r["join_date"]) if r.get("join_date") else today()
            ex=dt.date.fromisoformat(r["expiry"]) if r.get("expiry") else add_months(jd,PLANS[pl]);am=int(r.get("amount") or 0)
            assert am>=0
        except Exception:bad.append({"row":i,"name":r.get("name"),"phone":r.get("phone"),"why":"invalid/duplicate"});continue
        seen.add(ph);ok.append((r["name"],ph,pl,jd,ex,am))
    return ok,bad

@router.post("/import/upload")
async def imp_upload(file:UploadFile=File(...),confirm:bool=Form(False),g=Depends(owner),db=Depends(get_db)):
    extension=os.path.splitext(file.filename or "")[1].lower()
    if extension not in(".csv",".xlsx"):raise HTTPException(415,"Upload a .csv or .xlsx file")
    raw=await file.read(5*1024*1024+1)
    if len(raw)>5*1024*1024:raise HTTPException(413,"Upload must be 5 MB or smaller")
    if extension==".csv":
        try:text=raw.decode("utf-8-sig")
        except UnicodeDecodeError:raise HTTPException(400,"CSV must use UTF-8 encoding")
    else:
        try:
            from openpyxl import load_workbook
            workbook=load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
            worksheet=workbook.active;rows=worksheet.iter_rows(values_only=True)
            output=io.StringIO();writer=csv.writer(output)
            for row in rows:
                writer.writerow([value.date().isoformat() if isinstance(value,dt.datetime) else
                                 value.isoformat() if isinstance(value,dt.date) else
                                 "" if value is None else str(value) for value in row])
            workbook.close();text=output.getvalue()
        except Exception as exc:
            raise HTTPException(400,"Could not read the Excel workbook") from exc
    ok,bad=preview_import(db,g,text)
    if confirm and ok:
        require_active_plan(db,g)
        for n,ph,pl,jd,ex,am in ok:new_member(db,g.id,n,ph,pl,am,False,False,jd).expiry=ex
        db.commit()
    return {"valid":len(ok),"invalid":bad[:50],"imported":len(ok) if confirm else 0,
            "preview":[{"name":n,"phone":ph[:2]+"******"+ph[-2:],"plan":pl,"amount":am,"join_date":str(jd),"expiry":str(ex)}
                       for n,ph,pl,jd,ex,am in ok[:25]]}
# ---- QR attendance (scan -> OTP -> explicit approve) ----
def active_qr(db,g):
    q=db.scalar(select(Qr).where(Qr.gym_id==g.id,Qr.active==True))
    if not q:q=Qr(gym_id=g.id,token=secrets.token_urlsafe(16));db.add(q);db.commit()
    return q
@router.post("/qr/rotate")
def rotate(g=Depends(owner),db=Depends(get_db)):
    for q in db.scalars(select(Qr).where(Qr.gym_id==g.id)):q.active=False
    db.commit();active_qr(db,g);return {"ok":True}
@router.get("/qr/link")
def qrlink(request:Request,g=Depends(owner),db=Depends(get_db)):return {"url":f"{site_url(request)}/scan/{active_qr(db,g).token}"}
@router.get("/qr/png")
def qrpng(request:Request,g=Depends(owner),db=Depends(get_db)):
    import qrcode;b=io.BytesIO();qrcode.make(f"{site_url(request)}/scan/{active_qr(db,g).token}").save(b,"PNG");return Response(b.getvalue(),media_type="image/png")
def member_side_active(db,gym_id):
    """Members use the platform too (QR check-in, /me portal): they are frozen together with their gym."""
    if gym_frozen(db,gym_id):raise HTTPException(403,FROZEN_MESSAGE)
def qr_gym(db,t):
    q=db.scalar(select(Qr).where(Qr.token==t,Qr.active==True))
    if not q:raise HTTPException(404,"Invalid or revoked QR")
    member_side_active(db,q.gym_id)
    return db.get(Gym,q.gym_id)
def find(db,g,phone):
    m=db.scalar(select(Member).where(Member.gym_id==g.id,Member.phone==phone_of(phone)))
    if not m:raise HTTPException(404,"Number not registered at this gym")
    return m
@router.post("/scan/{t}/otp")
def otp(t:str,b:PhoneInput,db=Depends(get_db)):
    g=qr_gym(db,t);m=find(db,g,b.phone);rl("otp"+m.phone,3,600);c=f"{secrets.randbelow(10**6):06d}"
    db.add(Otp(gym_id=g.id,phone=m.phone,code=hashlib.sha256(c.encode()).hexdigest(),exp=now()+dt.timedelta(minutes=5)));db.commit()
    if otp_mock():return {"otp":c,"note":"dev mode: OTP shown here. Set OTP_MOCK=0 to send via WhatsApp"}
    send_wa(m,g,f"Your check-in code is {c}");return {"sent":True}
@router.post("/scan/{t}/verify")
def verify(t:str,b:OtpVerification,db=Depends(get_db)):
    g=qr_gym(db,t);m=find(db,g,b.phone)
    o=db.scalar(select(Otp).where(Otp.gym_id==g.id,Otp.phone==m.phone).order_by(Otp.id.desc()))
    if not o or o.exp<now() or o.tries>=5:raise HTTPException(400,"OTP expired")
    o.tries+=1
    if not hmac.compare_digest(o.code,hashlib.sha256(b.otp.encode()).hexdigest()):db.commit();raise HTTPException(400,"Wrong OTP")
    o.tries=99;db.commit();p=f"{m.id}.{g.id}.{int(time.time())+600}"
    return {"session":p+"."+sign(p),"name":m.name,"expiry":str(m.expiry),"active":m.expiry>=today()}
@router.post("/scan/{t}/approve")
def scan_ok(t:str,b:ScanApproval,db=Depends(get_db)):
    g=qr_gym(db,t)
    try:
        mid,gid,exp,sig=b.session.split(".");assert hmac.compare_digest(sig,sign(f"{mid}.{gid}.{exp}")) and int(exp)>time.time() and int(gid)==g.id
    except Exception:raise HTTPException(401,"Session invalid for this gym")
    m=db.get(Member,int(mid))
    if m.expiry<today():raise HTTPException(400,"Membership expired")
    fresh=not db.scalar(select(Attendance.id).where(Attendance.member_id==m.id,Attendance.day==today()))
    if fresh:db.add(Attendance(gym_id=g.id,member_id=m.id,day=today()))
    m.last_visit=today()
    for j in db.scalars(select(Job).where(Job.member_id==m.id,Job.purpose.in_(("INACT","INACT2")),Job.status.in_(("PENDING","RETRYING")))):j.status="CANCELLED"
    record_audit(db,actor_role="MEMBER",gym_id=g.id,action="ATTENDANCE_RECORDED",entity="member",entity_id=m.id,after={"day":str(today()),"source":"qr"})
    db.commit()
    if fresh:
        from gympilot_core import drive   # lazy: avoids a circular import
        drive.append_attendance(g.id,m.id)
    return {"ok":True,"name":m.name}

def attendance_data(db,g,start,end):
    rows=db.execute(
        select(Attendance,Member).join(Member,Member.id==Attendance.member_id)
        .where(Attendance.gym_id==g.id,Attendance.day>=start,Attendance.day<=end)
        .order_by(Attendance.day.desc(),Attendance.id.desc())
    )
    records=[{"member_id":member.id,"member_code":member.code,"name":member.name,
              "phone":mask(member.phone),"day":visit.day} for visit,member in rows]
    totals={}
    for record in records:totals[record["day"]]=totals.get(record["day"],0)+1
    return records,totals

@router.get("/attendance")
def gym_attendance(start_date:dt.date|None=None,end_date:dt.date|None=None,g=Depends(owner),db=Depends(get_db)):
    start,end=date_range(start_date,end_date,0)
    records,totals=attendance_data(db,g,start,end)
    return {"start_date":str(start),"end_date":str(end),"total_checkins":len(records),
            "unique_members":len({record["member_id"] for record in records}),
            "today_checkins":db.scalar(select(func.count()).select_from(Attendance).where(
                Attendance.gym_id==g.id,Attendance.day==today())) or 0,
            "daily_counts":[{"day":str(day),"count":count} for day,count in sorted(totals.items())],
            "attendance":[{**record,"day":str(record["day"])} for record in records]}

@router.get("/attendance/export.xlsx")
def gym_attendance_export(start_date:dt.date|None=None,end_date:dt.date|None=None,g=Depends(owner),db=Depends(get_db)):
    start,end=date_range(start_date,end_date,0)
    records,totals=attendance_data(db,g,start,end)
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill
    wb=Workbook();summary=wb.active;summary.title="Summary"
    summary.append(["GymPilot attendance report"])
    summary.append(["Gym",excel_safe(g.name)]);summary.append(["Date range",str(start),str(end)])
    summary.append(["Total check-ins",len(records)])
    summary.append(["Unique members",len({record["member_id"] for record in records})])
    for cell in summary[1]:cell.font=Font(bold=True,size=14,color="FFFFFF");cell.fill=PatternFill("solid",fgColor="0C4945")
    summary.append([]);summary.append(["Date","Check-ins"])
    for day,count in sorted(totals.items()):summary.append([str(day),count])
    ws=wb.create_sheet("Attendance")
    ws.append(["Date","Member ID","Member code","Member name","Phone"])
    for record in records:
        ws.append([str(record["day"]),record["member_id"],excel_safe(record["member_code"]),
                   excel_safe(record["name"]),excel_safe(record["phone"])])
    for sheet in (summary,ws):
        sheet.freeze_panes="A2";sheet.auto_filter.ref=sheet.dimensions
        for cell in sheet[1]:
            cell.font=Font(bold=True,color="FFFFFF");cell.fill=PatternFill("solid",fgColor="126B62")
        for column in sheet.columns:
            letter=column[0].column_letter
            sheet.column_dimensions[letter].width=min(max(max(len(str(cell.value or "")) for cell in column)+2,12),38)
    output=io.BytesIO();wb.save(output)
    return Response(output.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":f'attachment; filename="attendance-{start}-{end}.xlsx"'})

# ---- reports ----
def report_member_conditions(q,subscription):
    conditions=[]
    term=q.strip()
    if term:
        matches=[Member.name.ilike(f"%{term}%"),Member.code.ilike(f"%{term}%"),Member.phone.ilike(f"%{term}%")]
        digits="".join(char for char in term if char.isdigit())
        if digits and digits!=term:matches.append(Member.phone.ilike(f"%{digits}%"))
        if term.isdecimal() and len(term)<=12:matches.append(Member.id==int(term))
        conditions.append(or_(*matches))
    if subscription in PLANS:conditions.append(Member.plan==subscription)
    elif subscription=="Active":conditions.append(Member.expiry>=today())
    elif subscription=="Expired":conditions.append(Member.expiry<today())
    elif subscription:raise HTTPException(400,"Invalid membership filter")
    return conditions

def report_window_conditions(date_column,start,end):
    conditions=[]
    if start:conditions.append(date_column>=start)
    if end:conditions.append(date_column<=end)
    return conditions


def report_datetime_conditions(date_column,start,end):
    conditions=[]
    if start:conditions.append(date_column>=dt.datetime.combine(start,dt.time.min)-IST)
    if end:conditions.append(date_column<dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST)
    return conditions


def table(db,g,kind,start_date=None,end_date=None,q="",subscription=""):
    start,end=date_range(start_date,end_date)
    member_conditions=report_member_conditions(q,subscription)
    if kind=="members":
        conditions=[Member.gym_id==g.id,*report_window_conditions(Member.join_date,start,end),*member_conditions]
        members=db.scalars(select(Member).where(*conditions).order_by(Member.join_date.desc(),Member.id.desc()))
        return ["Member ID","Member code","Name","Phone","Subscription","Amount","Joined","Expiry","Last visit"],[
            [m.id,m.code,m.name,m.phone,m.plan,m.amount,str(m.join_date),str(m.expiry),str(m.last_visit or "")] for m in members]
    if kind=="payments":
        conditions=[Payment.gym_id==g.id,*report_window_conditions(Payment.paid_on,start,end),*member_conditions]
        rows=db.execute(select(Payment,Member).join(Member,Member.id==Payment.member_id).where(*conditions).order_by(Payment.paid_on.desc(),Payment.id.desc()))
        return ["Member ID","Member code","Name","Phone","Subscription","Amount","Method","UPI app","Payer UPI ID","UPI transaction ID","Date"],[
            [m.id,m.code,m.name,m.phone,m.plan,p.amount,p.method,p.upi_app,p.upi_id,p.transaction_id,str(p.paid_on)] for p,m in rows]
    if kind=="attendance":
        conditions=[Attendance.gym_id==g.id,*report_window_conditions(Attendance.day,start,end),*member_conditions]
        rows=db.execute(select(Attendance,Member).join(Member,Member.id==Attendance.member_id).where(*conditions).order_by(Attendance.day.desc(),Attendance.id.desc()))
        return ["Member ID","Member code","Name","Phone","Subscription","Check-in date"],[
            [m.id,m.code,m.name,m.phone,m.plan,str(visit.day)] for visit,m in rows]
    if kind=="automations":
        conditions=[Job.gym_id==g.id,*report_datetime_conditions(Job.created,start,end),*member_conditions]
        rows=db.execute(select(Job,Member).join(Member,Member.id==Job.member_id).where(*conditions).order_by(Job.created.desc(),Job.id.desc()))
        return ["Job ID","Member ID","Member code","Name","Phone","Channel","Purpose","Status","Provider","Attempts","Error","Run at","Created"],[
            [job.id,member.id,member.code,member.name,member.phone,job.kind,job.purpose,job.status,job.provider,job.tries,job.error,job.run_at.isoformat(),job.created.isoformat()] for job,member in rows]
    if kind=="events":
        conditions=[IntegrationEvent.gym_id==g.id,*report_datetime_conditions(IntegrationEvent.created_at,start,end),*report_member_conditions("",subscription)]
        term=q.strip()
        if term:
            matches=[IntegrationEvent.event_type.ilike(f"%{term}%"),IntegrationEvent.member_name.ilike(f"%{term}%"),
                     IntegrationEvent.phone.ilike(f"%{term}%"),IntegrationEvent.detail.ilike(f"%{term}%"),
                     Member.name.ilike(f"%{term}%"),Member.code.ilike(f"%{term}%"),Member.phone.ilike(f"%{term}%")]
            if term.isdecimal():matches.extend((IntegrationEvent.member_id==int(term),Member.id==int(term)))
            digits="".join(char for char in term if char.isdigit())
            if digits and digits!=term:matches.extend((IntegrationEvent.phone.ilike(f"%{digits}%"),Member.phone.ilike(f"%{digits}%")))
            conditions.append(or_(*matches))
        rows=db.execute(select(IntegrationEvent,Member).outerjoin(Member,Member.id==IntegrationEvent.member_id).where(*conditions).order_by(IntegrationEvent.created_at.desc(),IntegrationEvent.id.desc()))
        return ["Event ID","Occurred at","Event","Member ID","Member","Phone","Detail"],[
            [event.event_id,event.created_at.isoformat(),event.event_type,event.member_id,member.name if member else event.member_name,event.phone,event.detail] for event,member in rows]
    raise HTTPException(404)

def excel_safe(value):
    if isinstance(value,str) and value.lstrip().startswith(("=","+","-","@")):return "'"+value
    return value

def excel_sheet(wb,title,head,rows):
    ws=wb.create_sheet(title);ws.append(head)
    for row in rows:ws.append([excel_safe(value) for value in row])
    ws.freeze_panes="A2";ws.auto_filter.ref=ws.dimensions
    for column in ws.columns:
        letter=column[0].column_letter
        ws.column_dimensions[letter].width=min(max(max(len(str(cell.value or "")) for cell in column)+2,12),38)
    return ws

@router.get("/reports/export.xlsx")
def reports_export(start_date:dt.date|None=None,end_date:dt.date|None=None,q:str="",subscription:str="",
                   g=Depends(owner),db=Depends(get_db)):
    start,end=date_range(start_date,end_date,29)
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill
    wb=Workbook();summary=wb.active;summary.title="Summary"
    summary.append(["GymPilot filtered report"]);summary.append(["Date range",str(start),str(end)])
    summary.append(["Member search",q.strip() or "All"]);summary.append(["Subscription",subscription or "All"])
    for cell in summary[1]:cell.font=Font(bold=True,size=14,color="FFFFFF");cell.fill=PatternFill("solid",fgColor="0C4945")
    for kind in("members","payments","attendance","automations","events"):
        head,rows=table(db,g,kind,start,end,q,subscription)
        title={"automations":"Automations","events":"Events"}.get(kind,kind.title())
        excel_sheet(wb,title,head,rows)
        summary.append([title,len(rows)])
        if kind=="payments":summary.append(["Payment total",sum(row[5] for row in rows)])
    summary.column_dimensions["A"].width=24;summary.column_dimensions["B"].width=28;summary.column_dimensions["C"].width=28
    output=io.BytesIO();wb.save(output)
    return Response(output.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":f'attachment; filename="gympilot-report-{start}-{end}.xlsx"'})

@router.get("/reports/{kind}/{fmt}")
def report(kind:str,fmt:str,start_date:dt.date|None=None,end_date:dt.date|None=None,q:str="",subscription:str="",
           g=Depends(owner),db=Depends(get_db)):
    if kind not in("members","payments","attendance","automations","events") or fmt not in("xlsx","pdf"):raise HTTPException(404)
    head,rows=table(db,g,kind,start_date,end_date,q,subscription);buf=io.BytesIO()
    if fmt=="xlsx":
        from openpyxl import Workbook;wb=Workbook();ws=wb.active;ws.append(head)
        for row in rows:ws.append([excel_safe(value) for value in row])
        wb.save(buf);mt="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        from reportlab.pdfgen import canvas;c=canvas.Canvas(buf);y=800;c.setFont("Helvetica",8)
        for row in [head]+rows:
            if y<40:c.showPage();c.setFont("Helvetica",8);y=800
            c.drawString(30,y," | ".join(map(str,row))[:150]);y-=14
        c.save();mt="application/pdf"
    return Response(buf.getvalue(),media_type=mt,headers={"Content-Disposition":f'attachment; filename="{kind}.{fmt}"'})
@pages.get("/scan/{t}")
def sp(t:str):return FileResponse(ST+"/scan.html")

# ---- support tickets ----
TICKET_STATUSES={"OPEN","IN_PROGRESS","WAITING_ON_GYM","RESOLVED","CLOSED"}
TICKET_PRIORITIES={"LOW","NORMAL","HIGH","URGENT"}

def platform_support_allowed(usr,db):
    if usr.role=="MASTER":return True
    if usr.role!="MASTER_STAFF":return False
    access=db.scalar(select(PlatformStaffPerm).where(PlatformStaffPerm.user_id==usr.id))
    return bool(access and "support" in access.perms.split(","))

def support_gym(usr=Depends(cur),db=Depends(get_db)):
    if usr.role!="OWNER" or not usr.gym_id:raise HTTPException(403,"Gym owner access required")
    gym=db.get(Gym,usr.gym_id)
    if not gym:raise HTTPException(404,"Gym not found")
    return gym

def ticket_dict(ticket,gym_name=None):
    data={"id":ticket.id,"subject":ticket.subject,"description":ticket.description,"status":ticket.status,
          "priority":ticket.priority,"created_at":ticket.created_at.isoformat(),"updated_at":ticket.updated_at.isoformat()}
    if gym_name is not None:data["gym"]=gym_name
    return data

@router.get("/support")
def support_tickets(start_date:dt.date|None=None,end_date:dt.date|None=None,g=Depends(support_gym),db=Depends(get_db)):
    start,end=date_range(start_date,end_date);conditions=[SupportTicket.gym_id==g.id]
    if start:conditions.append(SupportTicket.created_at>=dt.datetime.combine(start,dt.time.min)-IST)
    if end:conditions.append(SupportTicket.created_at<dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST)
    tickets=db.scalars(select(SupportTicket).where(*conditions).order_by(SupportTicket.updated_at.desc()))
    return [ticket_dict(ticket) for ticket in tickets]

@router.post("/support")
def create_support_ticket(b:SupportTicketCreate,g=Depends(support_gym),usr=Depends(cur),db=Depends(get_db)):
    subject=b.subject.strip();description=b.description.strip()
    if not subject or not description:raise HTTPException(400,"Subject and description are required")
    if len(subject)>160 or len(description)>5000:raise HTTPException(400,"Subject or description is too long")
    ticket=SupportTicket(gym_id=g.id,subject=subject,description=description)
    db.add(ticket);db.flush()
    record_audit(db,actor=usr,gym_id=g.id,action="SUPPORT_TICKET_CREATED",entity="support_ticket",entity_id=ticket.id,after={"status":"OPEN"})
    db.commit();db.refresh(ticket)
    return ticket_dict(ticket)

@router.get("/support/{tid}/messages")
def support_messages(tid:int,usr=Depends(cur),db=Depends(get_db)):
    ticket=db.get(SupportTicket,tid)
    if not ticket:raise HTTPException(404,"Ticket not found")
    if usr.role in ("MASTER","MASTER_STAFF"):
        if not platform_support_allowed(usr,db):raise HTTPException(403,"Platform role does not allow support access")
    elif usr.role!="OWNER" or usr.gym_id!=ticket.gym_id:
        raise HTTPException(403,"Not allowed to view this ticket")
    return [{"id":message.id,"body":message.body,"created_at":message.created_at.isoformat(),
             "author":"GymPilot" if message.user_id!=usr.id and db.get(User,message.user_id).role in("MASTER","MASTER_STAFF") else
             ("You" if message.user_id==usr.id else "Gym owner")}
            for message in db.scalars(select(SupportTicketMessage).where(SupportTicketMessage.ticket_id==tid).order_by(SupportTicketMessage.created_at))]

@router.post("/support/{tid}/messages")
def reply_support_ticket(tid:int,b:SupportTicketReply,usr=Depends(cur),db=Depends(get_db)):
    ticket=db.get(SupportTicket,tid)
    if not ticket:raise HTTPException(404,"Ticket not found")
    if usr.role in ("MASTER","MASTER_STAFF"):
        if not platform_support_allowed(usr,db):raise HTTPException(403,"Platform role does not allow support access")
    elif usr.role!="OWNER" or usr.gym_id!=ticket.gym_id:
        raise HTTPException(403,"Not allowed to reply to this ticket")
    body=b.body.strip()
    if not body or len(body)>5000:raise HTTPException(400,"Reply must be between 1 and 5000 characters")
    db.add(SupportTicketMessage(ticket_id=tid,user_id=usr.id,body=body))
    record_audit(db,actor=usr,gym_id=ticket.gym_id,action="SUPPORT_TICKET_REPLIED",entity="support_ticket",entity_id=tid,after={"length":len(body)})
    ticket.updated_at=now()
    if usr.role=="OWNER" and ticket.status in ("RESOLVED","CLOSED"):ticket.status="OPEN"
    elif usr.role=="OWNER":ticket.status="OPEN"
    elif ticket.status=="OPEN":ticket.status="IN_PROGRESS"
    db.commit()
    return {"ok":True}

@router.get("/admin/support")
def admin_support_tickets(_=Depends(master),db=Depends(get_db)):
    rows=db.execute(select(SupportTicket,Gym.name).join(Gym,Gym.id==SupportTicket.gym_id).order_by(SupportTicket.updated_at.desc()))
    return [ticket_dict(ticket,gym_name) for ticket,gym_name in rows]

@router.patch("/admin/support/{tid}")
def update_support_ticket(tid:int,b:SupportTicketUpdate,usr=Depends(master),db=Depends(get_db)):
    ticket=db.get(SupportTicket,tid)
    if not ticket:raise HTTPException(404,"Ticket not found")
    if b.status not in TICKET_STATUSES:raise HTTPException(400,"Invalid ticket status")
    if b.priority not in TICKET_PRIORITIES:raise HTTPException(400,"Invalid ticket priority")
    before={"status":ticket.status,"priority":ticket.priority}
    ticket.status=b.status;ticket.priority=b.priority;ticket.updated_at=now()
    record_audit(db,actor=usr,gym_id=ticket.gym_id,action="SUPPORT_TICKET_UPDATED",entity="support_ticket",entity_id=tid,
                 before=before,after={"status":ticket.status,"priority":ticket.priority})
    db.commit()
    return {"ok":True}

def record_member_response(db,g,m,text):
    """Remember that a member answered us and stop calling them about it."""
    m.last_response_at=now();m.last_response_text=(text or "")[:250]
    for j in db.scalars(select(Job).where(Job.member_id==m.id,Job.kind=="CALL",Job.status.in_(("PENDING","RETRYING")))):j.status="CANCELLED"

# ---- owner-facing daily report (preview, send now, history) ----
@router.get("/daily-report")
def daily_preview(date:dt.date|None=None,g=Depends(owner),db=Depends(get_db)):
    day=date or today()
    if day>today():raise HTTPException(400,"Date is in the future")
    report=daily_report.build_report(db,g,day);subject,text,html=daily_report.render(report)
    to,source=daily_report.owner_email(db,g)
    log=db.scalar(select(DailyReport).where(DailyReport.gym_id==g.id,DailyReport.report_date==day))
    return {"report":report,"subject":subject,"text":text,"html":html,"recipient":to,"recipient_source":source,
            "status":log.status if log else "NOT_SENT","error":log.error if log else "","report_hour":daily_report.report_hour()}
@router.post("/daily-report/send")
def daily_send(g=Depends(owner),usr=Depends(cur),db=Depends(get_db)):
    rl("dailyreport"+str(g.id),5,3600)
    log=daily_report.deliver(db,g,report_mailer_for(db,g),day=today(),channel="manual",force=True)
    record_audit(db,actor=usr,gym_id=g.id,action="DAILY_REPORT_SENT_MANUALLY",entity="gym",entity_id=g.id,after={"status":log.status,"to":log.recipient});db.commit()
    return {"status":log.status,"recipient":log.recipient,"error":log.error}
@router.get("/daily-report/whatsapp")
def daily_whatsapp_status(g=Depends(owner),db=Depends(get_db)):
    log=db.scalar(select(OwnerWaReport).where(OwnerWaReport.gym_id==g.id).order_by(OwnerWaReport.report_date.desc()))
    return {"params":daily_report.whatsapp_summary(db,g,today()),
            "last":{"date":str(log.report_date),"status":log.status,"error":log.error} if log else None}
@router.get("/daily-report/history")
def daily_history(g=Depends(owner),db=Depends(get_db)):
    return [{"date":str(r.report_date),"status":r.status,"recipient":r.recipient,"channel":r.channel,"attempts":r.attempts,"error":r.error}
            for r in db.scalars(select(DailyReport).where(DailyReport.gym_id==g.id).order_by(DailyReport.report_date.desc()).limit(14))]

# ================= v4: staff, branches, alerts, reset, member portal, webhooks =================
sha=lambda x:hashlib.sha256(x.encode()).hexdigest()
@router.post("/staff")
def add_staff(b:StaffCreate,g=Depends(owner),db=Depends(get_db)):
    if len(b.password)<8 or db.scalar(select(User.id).where(User.email==b.email)):raise HTTPException(400,"Weak password or email exists")
    u=User(gym_id=g.id,email=b.email,pw=hp(b.password),role="STAFF");db.add(u);db.flush()
    db.add(StaffPerm(user_id=u.id,perms=",".join(p for p in b.perms if p in("view","add","payments","attendance"))));db.commit();return {"ok":True}
@router.get("/staff")
def staff_list(g=Depends(owner),db=Depends(get_db)):
    return [{"id":u.id,"email":u.email,"perms":p.perms} for u,p in db.execute(select(User,StaffPerm).join(StaffPerm,StaffPerm.user_id==User.id).where(User.gym_id==g.id))]
@router.delete("/staff/{uid}")
def staff_del(uid:int,g=Depends(owner),db=Depends(get_db)):
    u=db.get(User,uid)
    if not u or u.gym_id!=g.id or u.role!="STAFF":raise HTTPException(404)
    p=db.scalar(select(StaffPerm).where(StaffPerm.user_id==uid))
    if p:db.delete(p)
    db.delete(u);db.commit();return {"ok":True}
@router.post("/branches")
def add_branch(b:BranchCreate,g=Depends(owner),db=Depends(get_db)):
    db.add(Branch(gym_id=g.id,name=b.name,address=b.address));db.commit();return {"ok":True}
@router.get("/branches")
def branches(g=Depends(owner),db=Depends(get_db)):
    return [{"id":x.id,"name":x.name,"address":x.address,"members":db.query(MemberBranch).filter(MemberBranch.branch_id==x.id,MemberBranch.gym_id==g.id).count()} for x in db.scalars(select(Branch).where(Branch.gym_id==g.id))]
@router.put("/members/{mid}/branch")
def set_branch(mid:int,b:BranchAssignment,g=Depends(owner),db=Depends(get_db)):
    m=db.get(Member,mid);br=db.get(Branch,b.branch_id)
    if not m or m.gym_id!=g.id or not br or br.gym_id!=g.id:raise HTTPException(404)
    x=db.scalar(select(MemberBranch).where(MemberBranch.member_id==mid))
    if x:x.branch_id=br.id
    else:db.add(MemberBranch(gym_id=g.id,member_id=mid,branch_id=br.id))
    db.commit();return {"ok":True}
@router.get("/notifications")
def notifs(start_date:dt.date|None=None,end_date:dt.date|None=None,g=Depends(owner),db=Depends(get_db)):
    start,end=date_range(start_date,end_date);conditions=[Notif.gym_id==g.id]
    if start:conditions.append(Notif.created>=dt.datetime.combine(start,dt.time.min)-IST)
    if end:conditions.append(Notif.created<dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST)
    return [{"kind":n.kind,"text":n.text,"read":n.read,"created":str(n.created)[:16]} for n in db.scalars(select(Notif).where(*conditions).order_by(Notif.id.desc()).limit(100))]
@router.post("/notifications/read")
def notifs_read(g=Depends(owner),db=Depends(get_db)):
    for n in db.scalars(select(Notif).where(Notif.gym_id==g.id,Notif.read==False)):n.read=True
    db.commit();return {"ok":True}
def mail(to,subj,body,att=None,html=None,smtp=None,from_name=None,reply_to=None):
    """Send e-mail. `smtp` (dict host/port/user/password/from) is a gym's own mailbox; without it the platform SMTP_* is used.
    Returns False (and sends nothing) when no SMTP is available."""
    cfg=smtp or ({"host":os.getenv("SMTP_HOST"),"port":int(os.getenv("SMTP_PORT","587")),"user":os.getenv("SMTP_USER"),
                  "password":os.getenv("SMTP_PASS"),"from":os.getenv("SMTP_FROM") or os.getenv("SMTP_USER")} if os.getenv("SMTP_HOST") else None)
    if not cfg:print("MAIL not configured:",subj);return False
    import smtplib;from email.message import EmailMessage;from email.utils import formataddr
    m=EmailMessage();m["From"]=formataddr((from_name,cfg["from"])) if from_name else cfg["from"];m["To"]=to;m["Subject"]=subj;m.set_content(body)
    if reply_to:m["Reply-To"]=reply_to
    if html:m.add_alternative(html,subtype="html")
    if att:m.add_attachment(att[1],maintype="application",subtype="pdf",filename=att[0])
    port=int(cfg["port"])
    if port==465:
        with smtplib.SMTP_SSL(cfg["host"],port,timeout=30) as s:
            s.login(cfg["user"],cfg["password"]);s.send_message(m)
    else:
        with smtplib.SMTP(cfg["host"],port,timeout=30) as s:
            s.starttls();s.login(cfg["user"],cfg["password"]);s.send_message(m)
    return True
def gym_smtp(db,gid):
    r=db.scalar(select(GymMail).where(GymMail.gym_id==gid))
    return {"host":r.host,"port":r.port,"user":r.username,"password":_fernet().decrypt(r.password.encode()).decode(),"from":r.from_addr} if r else None
def report_mailer_for(db,g):
    """The report goes TO the owner's registered address. It is sent FROM the gym's own mailbox when connected;
    otherwise through the platform relay, labelled with the gym's name, with Reply-To set to the owner
    (a relay cannot honestly send "as" gyma@gmail.com: that fails SPF/DKIM and lands in spam)."""
    smtp=gym_smtp(db,g.id);owner_to,_=daily_report.owner_email(db,g)
    def send(to,subject,text,html):
        return mail(to,subject,text,html=html,smtp=smtp,from_name=None if smtp else f"{g.name} via GymPilot",reply_to=None if smtp else owner_to)
    return send
def report_due(db,g):
    daily_report.deliver_due(db,g,report_mailer_for(db,g))
    daily_report.deliver_whatsapp_due(db,g,wa_post)
@router.post("/auth/forgot")
def forgot(b:PasswordResetRequest,db=Depends(get_db)):
    throttle("fg"+b.email);u=db.scalar(select(User).where(User.email==b.email));out={"ok":True}
    if u:
        t=secrets.token_urlsafe(24);db.add(ResetTok(user_id=u.id,h=sha(t),exp=now()+dt.timedelta(minutes=30)));db.commit()
        try:mail(u.email,"GymPilot password reset",f"Reset link (valid 30 min): {runtime.mail_base_url()}/?reset={t}")
        except Exception as e:print("mail err",e)
        if os.getenv("DEV_RESET")=="1":out["dev_token"]=t
    return out
@router.post("/auth/reset")
def reset(b:PasswordReset,db=Depends(get_db)):
    r=db.scalar(select(ResetTok).where(ResetTok.h==sha(b.token)))
    if len(b.password)<8 or not r or r.exp<now():raise HTTPException(400,"Invalid or expired")
    db.get(User,r.user_id).pw=hp(b.password);db.delete(r);db.commit();return {"ok":True}
# member portal (phone + OTP, no password)
def me_find(db,pid,phone):
    g=db.scalar(select(Gym).where(Gym.public_id==pid));m=db.scalar(select(Member).where(Member.gym_id==g.id,Member.phone==phone_of(phone))) if g else None
    if not m:raise HTTPException(404,"Not found")
    member_side_active(db,g.id)
    return g,m
@router.post("/me/otp")
def me_otp(b:MemberOtpRequest,db=Depends(get_db)):
    g,m=me_find(db,b.public_id,b.phone);rl("me"+m.phone,3,600);c=f"{secrets.randbelow(10**6):06d}"
    db.add(Otp(gym_id=g.id,phone=m.phone,code=sha(c),exp=now()+dt.timedelta(minutes=5)));db.commit()
    if otp_mock():return {"otp":c}
    send_wa(m,g,f"Your login code is {c}");return {"sent":True}
@router.post("/me/verify")
def me_verify(b:MemberOtpVerify,db=Depends(get_db)):
    g,m=me_find(db,b.public_id,b.phone);o=db.scalar(select(Otp).where(Otp.gym_id==g.id,Otp.phone==m.phone).order_by(Otp.id.desc()))
    if not o or o.exp<now() or o.tries>=5:raise HTTPException(400,"OTP expired")
    o.tries+=1
    if not hmac.compare_digest(o.code,sha(b.otp)):db.commit();raise HTTPException(400,"Wrong OTP")
    o.tries=99;db.commit();p=f"M.{m.id}.{g.id}.{int(time.time())+3600}";return {"session":p+"."+sign(p)}
@router.get("/me")
def me(req:Request,db=Depends(get_db)):
    try:
        k,mid,gid,exp,sig=req.headers.get("x-session","").split(".");assert k=="M" and hmac.compare_digest(sig,sign(f"M.{mid}.{gid}.{exp}")) and int(exp)>time.time()
        m=db.get(Member,int(mid));assert m and m.gym_id==int(gid)
    except Exception:raise HTTPException(401,"Session invalid")
    member_side_active(db,m.gym_id)
    g=db.get(Gym,m.gym_id);t=today()
    return {"gym":g.name,"name":m.name,"plan":m.plan,"expiry":str(m.expiry),"days_left":(m.expiry-t).days,"status":"Active" if m.expiry>=t else "Expired","last_visit":str(m.last_visit or ""),
      "payments":[{"amount":p.amount,"method":p.method,"date":str(p.paid_on)} for p in db.scalars(select(Payment).where(Payment.member_id==m.id).order_by(Payment.id.desc()).limit(10))],
      "attendance":[str(a.day) for a in db.scalars(select(Attendance).where(Attendance.member_id==m.id).order_by(Attendance.day.desc()).limit(30))]}

def member_from_session(req,db):
    try:
        key,mid,gid,exp,sig=req.headers.get("x-session","").split(".")
        if key!="M" or not hmac.compare_digest(sig,sign(f"M.{mid}.{gid}.{exp}") ) or int(exp)<=time.time():
            raise ValueError
        member=db.get(Member,int(mid))
        if not member or member.gym_id!=int(gid):raise ValueError
        gym=db.get(Gym,member.gym_id)
        if not gym:raise ValueError
    except (ValueError,TypeError):
        raise HTTPException(401,"Member session invalid or expired")
    member_side_active(db,gym.id)
    return member,gym

def member_ticket_view(ticket,member=None):
    return {"id":ticket.id,"subject":ticket.subject,"description":ticket.description,"status":ticket.status,
            "created_at":ticket.created_at.isoformat(),"updated_at":ticket.updated_at.isoformat(),
            **({"member":member.name,"member_code":member.code,"phone":member.phone[:2]+"******"+member.phone[-2:]} if member else {})}

@router.get("/me/tickets")
def member_ticket_list(req:Request,db=Depends(get_db)):
    member,gym=member_from_session(req,db)
    return [member_ticket_view(ticket) for ticket in db.scalars(select(GymMemberTicket).where(
        GymMemberTicket.member_id==member.id,GymMemberTicket.gym_id==gym.id).order_by(GymMemberTicket.updated_at.desc()))]

@router.post("/me/tickets")
def member_ticket_create(b:GymMemberTicketCreate,req:Request,db=Depends(get_db)):
    member,gym=member_from_session(req,db)
    rl(f"member-ticket:{member.id}",5,3600)
    subject=b.subject.strip();description=b.description.strip()
    if not subject or not description:raise HTTPException(400,"Subject and description are required")
    ticket=GymMemberTicket(gym_id=gym.id,member_id=member.id,subject=subject,description=description)
    db.add(ticket);db.flush()
    record_audit(db,actor_role="MEMBER",gym_id=gym.id,action="MEMBER_SUPPORT_TICKET_CREATED",
                 entity="gym_member_ticket",entity_id=ticket.id,after={"member_id":member.id})
    notify(db,gym.id,f"New member support ticket: {subject[:120]}","ALERT")
    db.commit();db.refresh(ticket)
    return member_ticket_view(ticket)

@router.get("/me/tickets/{tid}/messages")
def member_ticket_messages(tid:int,req:Request,db=Depends(get_db)):
    member,gym=member_from_session(req,db);ticket=db.get(GymMemberTicket,tid)
    if not ticket or ticket.member_id!=member.id or ticket.gym_id!=gym.id:raise HTTPException(404,"Ticket not found")
    return [{"id":message.id,"author":"Your gym" if message.sender_role=="OWNER" else "You",
             "body":message.body,"created_at":message.created_at.isoformat()}
            for message in db.scalars(select(GymMemberTicketMessage).where(
                GymMemberTicketMessage.ticket_id==tid).order_by(GymMemberTicketMessage.created_at))]

@router.post("/me/tickets/{tid}/messages")
def member_ticket_reply(tid:int,b:GymMemberTicketReply,req:Request,db=Depends(get_db)):
    member,gym=member_from_session(req,db);ticket=db.get(GymMemberTicket,tid)
    if not ticket or ticket.member_id!=member.id or ticket.gym_id!=gym.id:raise HTTPException(404,"Ticket not found")
    rl(f"member-ticket-reply:{member.id}",30,600)
    body=b.body.strip()
    if not body:raise HTTPException(400,"Reply cannot be empty")
    db.add(GymMemberTicketMessage(ticket_id=tid,sender_role="MEMBER",member_id=member.id,body=body))
    ticket.status="OPEN";ticket.updated_at=now()
    record_audit(db,actor_role="MEMBER",gym_id=gym.id,action="MEMBER_SUPPORT_TICKET_REPLIED",
                 entity="gym_member_ticket",entity_id=tid,after={"member_id":member.id})
    db.commit();return {"ok":True}

@router.get("/member-support")
def gym_member_tickets(start_date:dt.date|None=None,end_date:dt.date|None=None,g=Depends(owner),db=Depends(get_db)):
    start,end=date_range(start_date,end_date);conditions=[GymMemberTicket.gym_id==g.id]
    if start:conditions.append(GymMemberTicket.created_at>=dt.datetime.combine(start,dt.time.min)-IST)
    if end:conditions.append(GymMemberTicket.created_at<dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST)
    rows=db.execute(select(GymMemberTicket,Member).join(Member,Member.id==GymMemberTicket.member_id)
                    .where(*conditions).order_by(GymMemberTicket.updated_at.desc()))
    return [member_ticket_view(ticket,member) for ticket,member in rows]

@router.get("/member-support/{tid}/messages")
def gym_member_ticket_messages(tid:int,usr=Depends(cur),g=Depends(owner),db=Depends(get_db)):
    ticket=db.get(GymMemberTicket,tid)
    if not ticket or ticket.gym_id!=g.id:raise HTTPException(404,"Ticket not found")
    return [{"id":message.id,"author":"You" if message.sender_role=="OWNER" and message.user_id==usr.id else
             "Gym owner" if message.sender_role=="OWNER" else "Member",
             "body":message.body,"created_at":message.created_at.isoformat()}
            for message in db.scalars(select(GymMemberTicketMessage).where(
                GymMemberTicketMessage.ticket_id==tid).order_by(GymMemberTicketMessage.created_at))]

@router.post("/member-support/{tid}/messages")
def gym_member_ticket_reply(tid:int,b:GymMemberTicketReply,usr=Depends(cur),g=Depends(owner),db=Depends(get_db)):
    ticket=db.get(GymMemberTicket,tid)
    if not ticket or ticket.gym_id!=g.id:raise HTTPException(404,"Ticket not found")
    body=b.body.strip()
    if not body:raise HTTPException(400,"Reply cannot be empty")
    db.add(GymMemberTicketMessage(ticket_id=tid,sender_role="OWNER",user_id=usr.id,body=body))
    if ticket.status=="OPEN":ticket.status="IN_PROGRESS"
    ticket.updated_at=now()
    record_audit(db,actor=usr,gym_id=g.id,action="MEMBER_SUPPORT_TICKET_REPLIED",
                 entity="gym_member_ticket",entity_id=tid,after={"status":ticket.status})
    db.commit();return {"ok":True}

@router.patch("/member-support/{tid}")
def gym_member_ticket_status(tid:int,b:GymMemberTicketStatus,usr=Depends(cur),g=Depends(owner),db=Depends(get_db)):
    ticket=db.get(GymMemberTicket,tid)
    if not ticket or ticket.gym_id!=g.id:raise HTTPException(404,"Ticket not found")
    before=ticket.status;ticket.status=b.status;ticket.updated_at=now()
    record_audit(db,actor=usr,gym_id=g.id,action="MEMBER_SUPPORT_TICKET_STATUS_CHANGED",
                 entity="gym_member_ticket",entity_id=tid,before={"status":before},after={"status":ticket.status})
    db.commit();return {"status":ticket.status}

@pages.get("/me")
def mp():return FileResponse(ST+"/me.html")
# delivery-status webhooks
@router.get("/webhooks/whatsapp")
def wa_verify(request:Request):
    q=request.query_params;v=os.getenv("WA_VERIFY_TOKEN")
    if v and hmac.compare_digest(q.get("hub.verify_token",""),v):return Response(q.get("hub.challenge",""),media_type="text/plain")
    raise HTTPException(403)
def handle_inbound(db,msg,phone_number_id=""):
    """A member replied on WhatsApp: STOP opts out, anything else is logged and the owner is told.

    Replies also stop pending calls to that member (they have just answered us).
    """
    sender="".join(c for c in str(msg.get("from","")) if c.isdigit())
    if not sender:return None
    text=((msg.get("text") or {}).get("body") or (msg.get("button") or {}).get("text") or "").strip()
    ms=list(db.scalars(select(Member).where(Member.phone==sender)))
    if phone_number_id:   # a gym with its own WhatsApp number owns the replies sent to it
        own=[w.gym_id for w in db.scalars(select(GymWA).where(GymWA.phone_number_id==phone_number_id))]
        if own:ms=[m for m in ms if m.gym_id in own]
    if not ms:return None
    def last_sent(m):
        j=db.scalar(select(Job).where(Job.member_id==m.id,Job.kind=="WA",Job.dispatched_at.is_not(None)).order_by(Job.dispatched_at.desc()))
        return j.dispatched_at if j else dt.datetime.min
    m=max(ms,key=last_sent);g=db.get(Gym,m.gym_id);kind=reminders.classify_reply(text)
    if kind=="STOP":
        for other in ms:   # ms is already limited to the gym when it uses its own number
            if other.id!=m.id:
                other.opted_out=True
                for j in db.scalars(select(Job).where(Job.member_id==other.id,Job.status.in_(("PENDING","RETRYING")))):j.status="CANCELLED"
        m.opted_out=True
        for j in db.scalars(select(Job).where(Job.member_id==m.id,Job.status.in_(("PENDING","RETRYING")))):j.status="CANCELLED"
        record_audit(db,actor_role="MEMBER",gym_id=g.id,action="MEMBER_MESSAGING_OPTED_OUT",entity="member",entity_id=m.id,after={"opted_out":True,"via":"whatsapp_reply"})
        notify(db,g.id,f"{m.name} replied STOP and has been opted out of messages and calls.","INFO")
    else:
        record_member_response(db,g,m,text or "(reply)")
        notify(db,g.id,f"{m.name} wants to renew: \"{text[:80]}\"" if kind=="RENEW" else f"{m.name} replied: \"{text[:100]}\"","ALERT" if kind=="RENEW" else "INFO")
    return kind
@router.post("/webhooks/whatsapp")
async def wa_hook(req:Request,db=Depends(get_db)):
    body=await req.body();sec=os.getenv("WA_APP_SECRET","")
    if not sec or not hmac.compare_digest("sha256="+hmac.new(sec.encode(),body,hashlib.sha256).hexdigest(),req.headers.get("x-hub-signature-256","")):raise HTTPException(403,"Bad signature")
    for ent in json.loads(body).get("entry",[]):
        for ch in ent.get("changes",[]):
            for msg in ch.get("value",{}).get("messages",[]) or []:handle_inbound(db,msg,(ch.get("value",{}).get("metadata") or {}).get("phone_number_id",""))
            for st in ch.get("value",{}).get("statuses",[]):
                j=db.scalar(select(Job).where(Job.provider.endswith(":"+st.get("id","~"))))
                if not j:continue
                if st.get("status")=="failed":
                    j.status="FAILED";j.error=((st.get("errors") or [{}])[0].get("title") or "failed")[:200];notify(db,j.gym_id,f"WhatsApp delivery failed: {j.error}","ALERT")
                elif st.get("status") in("delivered","read"):j.error=st["status"]
    db.commit();return {"ok":True}
# ================= v5: MFA, email verification, AI assistant, monthly report, per-gym WhatsApp =================
# ---- MFA (TOTP, RFC 6238, works with Google Authenticator/Authy) ----
def totp(secret,at=None):
    key=base64.b32decode(secret+"="*(-len(secret)%8));h=hmac.new(key,struct.pack(">Q",int((at or time.time())//30)),"sha1").digest();o=h[-1]&15
    return f"{(struct.unpack('>I',h[o:o+4])[0]&0x7fffffff)%10**6:06d}"
def totp_ok(secret,code):return any(hmac.compare_digest(totp(secret,time.time()+d*30),str(code).strip()) for d in(-1,0,1))
def mfa_gate(db,usr,code):
    r=db.scalar(select(UserMfa).where(UserMfa.user_id==usr.id))
    if r and r.enabled:
        if not code:raise HTTPException(401,"MFA code required")
        if not totp_ok(r.secret,code):raise HTTPException(401,"Bad MFA code")
@router.post("/mfa/setup")
def mfa_setup(usr=Depends(cur),db=Depends(get_db)):
    r=db.scalar(select(UserMfa).where(UserMfa.user_id==usr.id))
    if r and r.enabled:raise HTTPException(400,"Already enabled")
    sec=base64.b32encode(os.urandom(10)).decode()
    if r:r.secret=sec
    else:db.add(UserMfa(user_id=usr.id,secret=sec))
    db.commit();return {"secret":sec,"uri":f"otpauth://totp/GymPilot:{usr.email}?secret={sec}&issuer=GymPilot"}
@router.post("/mfa/enable")
def mfa_enable(b:MfaCode,usr=Depends(cur),db=Depends(get_db)):
    r=db.scalar(select(UserMfa).where(UserMfa.user_id==usr.id))
    if not r or not totp_ok(r.secret,b.code):raise HTTPException(400,"Wrong code")
    r.enabled=True;db.commit();return {"ok":True}
@router.post("/mfa/disable")
def mfa_disable(b:MfaCode,usr=Depends(cur),db=Depends(get_db)):
    r=db.scalar(select(UserMfa).where(UserMfa.user_id==usr.id))
    if not r or not r.enabled or not totp_ok(r.secret,b.code):raise HTTPException(400,"Wrong code")
    db.delete(r);db.commit();return {"ok":True}
# ---- email verification (set REQUIRE_EMAIL_VERIFY=1 to pause sending until the owner verifies) ----
def send_verify(db,u):
    t=secrets.token_urlsafe(24);db.add(EV(user_id=u.id,h=sha(t)));db.commit()
    if os.getenv("DEV_RESET")=="1":print("DEV verify token:",t)
    try:mail(u.email,"Verify your GymPilot email",f"Verify: {runtime.mail_base_url()}/?verify={t}")
    except Exception as e:print("mail err",e)
def gym_verified(db,g):
    if os.getenv("REQUIRE_EMAIL_VERIFY","0")!="1":return True
    o=db.scalar(select(User).where(User.gym_id==g.id,User.role=="OWNER"));ev=db.scalar(select(EV).where(EV.user_id==o.id)) if o else None
    return (not ev) or ev.verified
@router.post("/auth/verify")
def verify_email(b:EmailVerification,db=Depends(get_db)):
    e=db.scalar(select(EV).where(EV.h==sha(b.token)))
    if not e:raise HTTPException(400,"Invalid link")
    e.verified=True;db.commit();return {"ok":True}
@router.post("/auth/resend")
def resend(usr=Depends(cur),db=Depends(get_db)):
    throttle("rs"+str(usr.id));e=db.scalar(select(EV).where(EV.user_id==usr.id))
    if e:db.delete(e);db.commit()
    send_verify(db,usr);return {"ok":True}
@router.get("/security")
def security(usr=Depends(cur),db=Depends(get_db)):
    m=db.scalar(select(UserMfa).where(UserMfa.user_id==usr.id));e=db.scalar(select(EV).where(EV.user_id==usr.id))
    return {"mfa":bool(m and m.enabled),"email_verified":(not e) or e.verified,"required":os.getenv("REQUIRE_EMAIL_VERIFY","0")=="1"}
# ---- AI assistant: read-only, tenant-scoped facts only; works without any AI key ----
def facts(db,g):
    t=today();ms=list(db.scalars(select(Member).where(Member.gym_id==g.id)));ps=list(db.scalars(select(Payment).where(Payment.gym_id==g.id)))
    act=[(m.name,(t-(m.last_visit or m.join_date)).days) for m in ms if m.expiry>=t]
    return {"members":len(ms),"active":len(act),"expired":sum(m.expiry<t for m in ms),"days_since_visit":sorted(act,key=lambda x:-x[1])[:100],
      "expiring_7d":[(m.name,str(m.expiry)) for m in ms if 0<=(m.expiry-t).days<=7],"collection_today":sum(p.amount for p in ps if p.paid_on==t),
      "revenue_month":sum(p.amount for p in ps if p.paid_on.replace(day=1)==t.replace(day=1)),
      "visits_last_7d":{str(t-dt.timedelta(days=i)):db.query(Attendance).filter(Attendance.gym_id==g.id,Attendance.day==t-dt.timedelta(days=i)).count() for i in range(7)},
      "failed_jobs":[f"{j.kind} {j.purpose}: {j.error}" for j in db.scalars(select(Job).where(Job.gym_id==g.id,Job.status=="FAILED").order_by(Job.id.desc()).limit(5))]}
def rule_answer(q,f):
    s=q.lower();n=re.search(r"(\d+)\s*day",s);n=int(n.group(1)) if n else 7
    if any(k in s for k in("visit","inactive","absent","not come")):
        l=[f"{a} ({b} days)" for a,b in f["days_since_visit"] if b>=n];return f"{len(l)} active member(s) not seen for {n}+ days: "+(", ".join(l[:20]) or "none")
    if "expir" in s or "renew" in s:l=f["expiring_7d"];return f"{len(l)} membership(s) expire within 7 days: "+(", ".join(f"{a} ({b})" for a,b in l) or "none")
    if any(k in s for k in("revenue","collection","money","income")):return f"Collected today: Rs{f['collection_today']}. This month: Rs{f['revenue_month']}."
    if "attend" in s or "trend" in s:return "Check-ins, last 7 days: "+", ".join(f"{d}: {c}" for d,c in sorted(f["visits_last_7d"].items()))
    if any(k in s for k in("fail","error","sync")):return "Recent failed messages/calls: "+("; ".join(f["failed_jobs"]) or "none")
    return f"{f['members']} members: {f['active']} active, {f['expired']} expired, {len(f['expiring_7d'])} expiring within 7 days. This month's revenue: Rs{f['revenue_month']}."
def ai_answer(q,f):   # any OpenAI-compatible endpoint; sees only this gym's computed facts, can take no actions
    u,k,mo=os.getenv("AI_BASE_URL"),os.getenv("AI_API_KEY"),os.getenv("AI_MODEL")
    if not(u and k and mo):return None
    try:
        r=requests.post(u.rstrip("/")+"/chat/completions",headers={"Authorization":"Bearer "+k},timeout=30,json={"model":mo,"messages":[
          {"role":"system","content":"You are a gym operations assistant. Answer ONLY from the JSON facts given. If they do not contain the answer, say so. You cannot take actions."},
          {"role":"user","content":f"Facts: {json.dumps(f)}\nQuestion: {q[:500]}"}]})
        r.raise_for_status();return r.json()["choices"][0]["message"]["content"]
    except Exception as e:print("ai err",e);return None
@router.post("/assistant")
def assistant(b:AssistantQuestion,g=Depends(owner),db=Depends(get_db)):
    rl("ai"+str(g.id),30,3600);f=facts(db,g);a=ai_answer(b.question,f)
    return {"answer":a or rule_answer(b.question,f),"mode":"ai" if a else "rules"}
# ---- automatic monthly report (1st of month, previous month, one per gym per month) ----
def build_pdf(db,g,s,e):
    t=today();ms=list(db.scalars(select(Member).where(Member.gym_id==g.id)))
    ps=list(db.scalars(select(Payment).where(Payment.gym_id==g.id,Payment.paid_on>=s,Payment.paid_on<=e)))
    visits=db.query(Attendance).filter(Attendance.gym_id==g.id,Attendance.day>=s,Attendance.day<=e).count();by={}
    for p in ps:by[p.method]=by.get(p.method,0)+p.amount
    L=[f"{g.name} - Monthly report, {s:%B %Y}","",f"New members: {sum(s<=m.join_date<=e for m in ms)}",f"Payments received: {len(ps)} (Rs{sum(p.amount for p in ps)})",f"Gym check-ins: {visits}","",
       f"Members now: {len(ms)}   Active: {sum(m.expiry>=t for m in ms)}   Expired: {sum(m.expiry<t for m in ms)}",f"Expiring in next 7 days: {sum(0<=(m.expiry-t).days<=7 for m in ms)}",
       f"Inactive {g.inactive_days}+ days: {sum(m.expiry>=t and (t-(m.last_visit or m.join_date)).days>=g.inactive_days for m in ms)}","","Revenue by payment method:"]+[f"  {k}: Rs{v}" for k,v in by.items()]
    from reportlab.pdfgen import canvas;b=io.BytesIO();c=canvas.Canvas(b);y=800
    for i,x in enumerate(L):c.setFont("Helvetica-Bold" if i==0 else "Helvetica",14 if i==0 else 11);c.drawString(50,y,x);y-=22
    c.save();return b.getvalue()
def make_monthly(db,g,s,e,force=False):
    key=s.strftime("%Y-%m");old=db.scalar(select(MReport).where(MReport.gym_id==g.id,MReport.month==key))
    if old and not force:return False
    if not db.scalar(select(Member.id).where(Member.gym_id==g.id,Member.join_date<=e)):return False   # nothing to report yet
    pdf=build_pdf(db,g,s,e)
    try:
        if old:old.pdf=pdf
        else:db.add(MReport(gym_id=g.id,month=key,pdf=pdf))
        db.commit()
    except Exception:db.rollback();return False   # another worker created it first
    o=db.scalar(select(User).where(User.gym_id==g.id,User.role=="OWNER"))
    try:
        if o:mail(o.email,f"{g.name} - monthly report {key}","Your monthly gym report is attached.",(f"report-{key}.pdf",pdf))
    except Exception as ex:print("report mail",ex)
    notify(db,g.id,f"Monthly report {key} is ready (Monthly tab)","INFO");db.commit();return True
def prev_month():
    f=today().replace(day=1);e=f-dt.timedelta(days=1);return e.replace(day=1),e
def monthly_due(db,g):
    if g.suspended:return
    s,e=prev_month();make_monthly(db,g,s,e)
@router.post("/monthly-reports/generate")
def mr_gen(b:MonthlyReportRequest,g=Depends(owner),db=Depends(get_db)):
    if b.month:
        try:s=dt.datetime.strptime(b.month,"%Y-%m").date()
        except ValueError:raise HTTPException(400,"month must be YYYY-MM")
        e=(s.replace(day=28)+dt.timedelta(days=4));e=e.replace(day=1)-dt.timedelta(days=1)
    else:s,e=prev_month()
    return {"created":make_monthly(db,g,s,e,b.force)}
@router.get("/monthly-reports")
def mr_list(g=Depends(owner),db=Depends(get_db)):return [{"month":r.month,"created":str(r.created)[:16]} for r in db.scalars(select(MReport).where(MReport.gym_id==g.id).order_by(MReport.month.desc()))]
@router.get("/monthly-reports/{month}")
def mr_get(month:str,g=Depends(owner),db=Depends(get_db)):
    r=db.scalar(select(MReport).where(MReport.gym_id==g.id,MReport.month==month))
    if not r:raise HTTPException(404)
    return Response(r.pdf,media_type="application/pdf",headers={"Content-Disposition":f'attachment; filename="report-{month}.pdf"'})
# ---- per-gym WhatsApp number (token encrypted at rest; set ENC_KEY = a Fernet key in production) ----
def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(os.getenv("ENC_KEY") or base64.urlsafe_b64encode(hashlib.sha256(("enc"+SECRET).encode()).digest()))
def wa_ready(gid):
    """True when this gym has connected its own WhatsApp number (or dev mock mode is on)."""
    with SL() as s:return bool(s.scalar(select(GymWA.id).where(GymWA.gym_id==gid))) or os.getenv("WA_MOCK")=="1"
def wa_cfg(gid):
    with SL() as s:
        r=s.scalar(select(GymWA).where(GymWA.gym_id==gid))
        return (_fernet().decrypt(r.token.encode()).decode(),r.phone_number_id,r.template) if r else None   # decrypt error -> job fails (never falls back to another number)
@router.put("/whatsapp")
def wa_set(b:WhatsAppConfig,g=Depends(owner),db=Depends(get_db)):
    shown,vname="",""
    if os.getenv("WA_SKIP_CHECK")!="1":
        try:
            r=requests.get(f"https://graph.facebook.com/v23.0/{b.phone_number_id.strip()}",params={"fields":"display_phone_number,verified_name"},headers={"Authorization":"Bearer "+b.token.strip()},timeout=15);r.raise_for_status()
            shown=r.json().get("display_phone_number","");vname=r.json().get("verified_name","")
        except Exception:raise HTTPException(400,"Meta rejected these credentials")
    enc=_fernet().encrypt(b.token.strip().encode()).decode();r=db.scalar(select(GymWA).where(GymWA.gym_id==g.id))
    if r:r.phone_number_id=b.phone_number_id.strip();r.token=enc;r.template=b.template.strip() or "gym_alert";r.display_phone=shown;r.verified_name=vname
    else:db.add(GymWA(gym_id=g.id,phone_number_id=b.phone_number_id.strip(),token=enc,template=b.template.strip() or "gym_alert",display_phone=shown,verified_name=vname))
    db.commit();return {"ok":True,"number":shown}
@router.get("/whatsapp")
def wa_get(g=Depends(owner),db=Depends(get_db)):
    r=db.scalar(select(GymWA).where(GymWA.gym_id==g.id))
    return {"connected":bool(r),"using":f"your own number {r.display_phone or r.phone_number_id}" if r else "not connected: no WhatsApp messages are sent until you connect your own number",
            "number":r.display_phone if r else "","verified_name":r.verified_name if r else "","phone_number_id":r.phone_number_id if r else "","template":r.template if r else ""}   # token never returned
@router.put("/report-mail")
def report_mail_set(b:ReportMailConfig,g=Depends(owner),db=Depends(get_db)):
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",b.from_addr.strip()):raise HTTPException(400,"Enter a valid From e-mail address")
    if os.getenv("MAIL_SKIP_CHECK")!="1":
        import smtplib
        try:
            with (smtplib.SMTP_SSL(b.host.strip(),b.port,timeout=15) if b.port==465 else smtplib.SMTP(b.host.strip(),b.port,timeout=15)) as s:
                if b.port!=465:s.starttls()
                s.login(b.username.strip(),b.password)
        except Exception:raise HTTPException(400,"Could not sign in to that mailbox. Check the host, port, username and app password.")
    enc=_fernet().encrypt(b.password.encode()).decode();r=db.scalar(select(GymMail).where(GymMail.gym_id==g.id))
    vals=dict(host=b.host.strip(),port=b.port,username=b.username.strip(),password=enc,from_addr=b.from_addr.strip())
    if r:
        for k,v in vals.items():setattr(r,k,v)
    else:db.add(GymMail(gym_id=g.id,**vals))
    db.commit();return {"ok":True}
@router.get("/report-mail")
def report_mail_get(g=Depends(owner),db=Depends(get_db)):
    r=db.scalar(select(GymMail).where(GymMail.gym_id==g.id));to,src=daily_report.owner_email(db,g)
    return {"own_mailbox":bool(r),"from":r.from_addr if r else "","host":r.host if r else "","to":to,"to_source":src,"enabled":bool(g.report_on)}
@router.delete("/report-mail")
def report_mail_del(g=Depends(owner),db=Depends(get_db)):
    r=db.scalar(select(GymMail).where(GymMail.gym_id==g.id))
    if r:db.delete(r);db.commit()
    return {"ok":True}
@router.delete("/whatsapp")
def wa_del(g=Depends(owner),db=Depends(get_db)):
    r=db.scalar(select(GymWA).where(GymWA.gym_id==g.id))
    if r:db.delete(r);db.commit()
    return {"ok":True}
