import os,io,re,csv,json,hmac,base64,struct,hashlib,secrets,time,datetime as dt,requests
from fastapi import APIRouter,BackgroundTasks,Depends,File,Form,HTTPException,Request,UploadFile
from fastapi.responses import FileResponse,Response
from sqlalchemy import func,select,or_
from app import owner,master,platform_owner,PLANS,PLATFORM_ROLES,IST,add_months,today,now,phone_of,sign,send_wa,emit,mask,queue,notify,hp,throttle,cur,SECRET,site_url,date_range,valid_exotel_callback_token
from gympilot_core.audit import record_audit
from gympilot_core.database import get_db,SL
from gympilot_core.models import User,Gym,Member,Payment,Attendance,Job,StaffPerm,PlatformStaffPerm,Notif,Enq,Qr,Otp,SubPlan,GymSub,Sheet,Branch,MemberBranch,ResetTok,UserMfa,EV,MReport,GymWA,SupportTicket,SupportTicketMessage,GymProfile,AnnualPlanPrice,SubscriptionPayment,AuditLog,GymMemberTicket,GymMemberTicketMessage,IntegrationEvent
from gympilot_core.schemas import PlanCreate,SubscriptionActivation,SubscriptionCheckout,MemberImport,PublicJoin,EnquiryApproval,PhoneInput,OtpVerification,ScanApproval,SheetConfig,SupportTicketCreate,SupportTicketReply,SupportTicketUpdate,GymMemberTicketCreate,GymMemberTicketReply,GymMemberTicketStatus,N8nJobCallback,N8nEventIn,N8nOptOut,StaffCreate,PlatformStaffCreate,BranchCreate,BranchAssignment,PasswordResetRequest,PasswordReset,MemberOtpRequest,MemberOtpVerify,MfaCode,EmailVerification,AssistantQuestion,MonthlyReportRequest,WhatsAppConfig,GymProfileUpdate
router=APIRouter();pages=APIRouter();ST=os.path.join(os.path.dirname(__file__),"static");_h={}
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
# ---- subscriptions ----
def sub_of(db,gid):
    s=db.scalar(select(GymSub).where(GymSub.gym_id==gid))
    if not s:s=GymSub(gym_id=gid,ends=today()+dt.timedelta(days=14));db.add(s);db.commit()   # 14-day trial
    return s
def check_limit(db,g,n=1):
    s=sub_of(db,g.id)
    if s.ends<today():raise HTTPException(402,"Subscription expired. Data is safe; renew to add members.")
    p=db.get(SubPlan,s.plan_id) if s.plan_id else None;lim=p.member_limit if p else 50
    if db.query(Member).filter(Member.gym_id==g.id).count()+n>lim:raise HTTPException(402,f"Member limit {lim} reached. Upgrade plan.")
def activate(db,gid,pid,months):
    s=sub_of(db,gid);s.plan_id=pid;s.ends=add_months(max(s.ends,today()),months)
def yearly_price(db,plan_id):
    return db.scalar(select(AnnualPlanPrice.price).where(AnnualPlanPrice.plan_id==plan_id)) or 0
@router.get("/subscription")
def mysub(start_date:dt.date|None=None,end_date:dt.date|None=None,g=Depends(owner),db=Depends(get_db)):
    s=sub_of(db,g.id);p=db.get(SubPlan,s.plan_id) if s.plan_id else None
    latest=db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.gym_id==g.id).order_by(SubscriptionPayment.id.desc()))
    start,end=date_range(start_date,end_date);conditions=[SubscriptionPayment.gym_id==g.id]
    if start:conditions.append(SubscriptionPayment.created_at>=dt.datetime.combine(start,dt.time.min)-IST)
    if end:conditions.append(SubscriptionPayment.created_at<dt.datetime.combine(end+dt.timedelta(days=1),dt.time.min)-IST)
    payments=list(db.scalars(select(SubscriptionPayment).where(*conditions).order_by(SubscriptionPayment.id.desc()).limit(100)))
    return {"plan":p.name if p else "Trial","status":"EXPIRED" if s.ends<today() else "ACTIVE","ends":str(s.ends),"limit":p.member_limit if p else 50,
      "used":db.query(Member).filter(Member.gym_id==g.id).count(),"razorpay_enabled":bool(os.getenv("RAZORPAY_KEY_ID") and os.getenv("RAZORPAY_KEY_SECRET")),
      "latest_payment":{"status":latest.status,"billing_cycle":latest.billing_cycle,"created_at":latest.created_at.isoformat()} if latest else None,
      "payments":[{"status":x.status,"billing_cycle":x.billing_cycle,"amount":x.amount_paise//100,
                   "created_at":x.created_at.isoformat()} for x in payments],
      "plans":[{"id":x.id,"name":x.name,"price":x.price,"monthly_price":x.price,"yearly_price":yearly_price(db,x.id),"member_limit":x.member_limit} for x in db.scalars(select(SubPlan))]}
@router.post("/admin/plans")
def newplan(b:PlanCreate,usr=Depends(master),db=Depends(get_db)):
    name=b.name.strip()
    if not name:raise HTTPException(400,"Plan name is required")
    if b.price<1 or b.yearly_price<0 or b.member_limit<1:raise HTTPException(400,"Prices and member limit must be positive")
    plan=SubPlan(name=name,price=b.price,member_limit=b.member_limit);db.add(plan);db.flush()
    if b.yearly_price:db.add(AnnualPlanPrice(plan_id=plan.id,price=b.yearly_price))
    record_audit(db,actor=usr,action="PLAN_CREATED",entity="subscription_plan",entity_id=plan.id,
                 after={"name":plan.name,"monthly_price":plan.price,"yearly_price":b.yearly_price,"member_limit":plan.member_limit})
    db.commit();return {"ok":True}
@router.get("/admin/plans")
def plans(_=Depends(master),db=Depends(get_db)):return [{"id":x.id,"name":x.name,"price":x.price,"monthly_price":x.price,"yearly_price":yearly_price(db,x.id),"member_limit":x.member_limit} for x in db.scalars(select(SubPlan))]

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

@router.post("/admin/gyms/{gid}/subscribe")
def subscribe(gid:int,b:SubscriptionActivation,usr=Depends(master),db=Depends(get_db)):
    if not db.get(SubPlan,b.plan_id) or not db.get(Gym,gid):raise HTTPException(404)
    old=db.scalar(select(GymSub).where(GymSub.gym_id==gid))
    before={"plan_id":old.plan_id,"ends":str(old.ends)} if old else {}
    activate(db,gid,b.plan_id,b.months)
    sub=db.scalar(select(GymSub).where(GymSub.gym_id==gid))
    record_audit(db,actor=usr,gym_id=gid,action="SUBSCRIPTION_ACTIVATED",entity="gym_subscription",entity_id=sub.id,
                 before=before,after={"plan_id":sub.plan_id,"ends":str(sub.ends),"months":b.months})
    db.commit();return {"ok":True}
@router.post("/subscription/checkout")
def subscription_checkout(request:Request,b:SubscriptionCheckout,g=Depends(owner),usr=Depends(cur),db=Depends(get_db)):
    key_id=os.getenv("RAZORPAY_KEY_ID","");key_secret=os.getenv("RAZORPAY_KEY_SECRET","")
    if not key_id or not key_secret:raise HTTPException(503,"Razorpay checkout is not configured")
    if b.billing_cycle not in ("monthly","yearly"):raise HTTPException(400,"Billing cycle must be monthly or yearly")
    plan=db.get(SubPlan,b.plan_id)
    if not plan:raise HTTPException(404,"Subscription plan not found")
    price=plan.price if b.billing_cycle=="monthly" else yearly_price(db,plan.id)
    if price<1:raise HTTPException(400,"This plan has no price for the selected billing cycle")
    months=1 if b.billing_cycle=="monthly" else 12
    reference=secrets.token_urlsafe(18)
    payment=SubscriptionPayment(gym_id=g.id,plan_id=plan.id,billing_cycle=b.billing_cycle,months=months,
                                amount_paise=price*100,reference_id=reference)
    db.add(payment);db.flush()
    profile=db.scalar(select(GymProfile).where(GymProfile.gym_id==g.id))
    owner_phone=profile.contact_phone if profile else ""
    owner_name=profile.owner_name if profile and profile.owner_name else g.name
    payload={"amount":price*100,"currency":"INR","accept_partial":False,
             "description":f"GymPilot {b.billing_cycle} plan - {plan.name}","reference_id":reference,
             "expire_by":int(time.time()+7*24*60*60),"customer":{"name":owner_name,
             "email":usr.email,**({"contact":owner_phone} if owner_phone else {})},
             "notify":{"email":True,"sms":bool(owner_phone)},"reminder_enable":True,
             "callback_url":site_url(request)+"/?billing=waiting",
             "callback_method":"get","notes":{"gym_id":str(g.id),"plan_id":str(plan.id),"months":str(months),"subscription_payment_id":str(payment.id)}}
    record_audit(db,actor=usr,gym_id=g.id,action="SUBSCRIPTION_CHECKOUT_CREATED",entity="subscription_payment",entity_id=payment.id,
                 after={"plan":plan.name,"cycle":b.billing_cycle,"amount":price,"status":"CREATING"})
    db.commit()
    try:
        response=requests.post("https://api.razorpay.com/v1/payment_links",auth=(key_id,key_secret),json=payload,timeout=20)
        response.raise_for_status();data=response.json()
        if not data.get("id") or not data.get("short_url"):raise ValueError("Razorpay returned no payment link")
    except (requests.RequestException,ValueError):
        payment.status="FAILED"
        record_audit(db,actor=usr,gym_id=g.id,action="SUBSCRIPTION_CHECKOUT_FAILED",entity="subscription_payment",
                     entity_id=payment.id,after={"plan":plan.name,"cycle":b.billing_cycle})
        db.commit()
        raise HTTPException(502,"Razorpay could not create a payment link. Check the provider configuration and try again.")
    payment.gateway_link_id=data["id"];payment.status="PENDING";db.commit()
    return {"payment_url":data["short_url"],"status":payment.status}
@router.post("/razorpay/webhook")
async def rzp(req:Request,db=Depends(get_db)):
    body=await req.body();sec=os.getenv("RAZORPAY_WEBHOOK_SECRET","")
    if not sec or not hmac.compare_digest(hmac.new(sec.encode(),body,hashlib.sha256).hexdigest(),req.headers.get("x-razorpay-signature","")):raise HTTPException(400,"Bad signature")
    try:e=json.loads(body)
    except json.JSONDecodeError:raise HTTPException(400,"Invalid webhook payload")
    event=e.get("event");payload=e.get("payload",{})
    payment_obj=payload.get("payment",{}).get("entity",{})
    link_obj=payload.get("payment_link",{}).get("entity",{})
    link_id=link_obj.get("id") or payment_obj.get("payment_link_id")
    payment=db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.gateway_link_id==link_id)) if link_id else None
    if payment and event in ("payment_link.paid","payment.captured") and payment.status!="PAID":
        payment.status="PAID";payment.gateway_payment_id=payment_obj.get("id","");payment.paid_at=now()
        activate(db,payment.gym_id,payment.plan_id,payment.months)
        record_audit(db,actor_role="SYSTEM",gym_id=payment.gym_id,action="SUBSCRIPTION_PAYMENT_CAPTURED",
                     entity="subscription_payment",entity_id=payment.id,
                     after={"plan_id":payment.plan_id,"cycle":payment.billing_cycle,"amount_paise":payment.amount_paise})
        db.commit()
    elif payment and event in ("payment.failed","payment_link.cancelled") and payment.status in ("CREATING","PENDING"):
        payment.status="FAILED"
        record_audit(db,actor_role="SYSTEM",gym_id=payment.gym_id,action="SUBSCRIPTION_PAYMENT_FAILED",
                     entity="subscription_payment",entity_id=payment.id,after={"cycle":payment.billing_cycle})
        db.commit()
    return {"ok":True}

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
        subscription=db.scalar(select(GymSub).where(GymSub.gym_id==gym.id))
        plan=db.get(SubPlan,subscription.plan_id) if subscription and subscription.plan_id else None
        items.append({"id":gym.id,"public_id":gym.public_id,"name":gym.name,"owner_email":owner_email,
                      "members":db.scalar(select(func.count()).select_from(Member).where(Member.gym_id==gym.id)) or 0,
                      "revenue":db.scalar(select(func.coalesce(func.sum(Payment.amount),0)).where(Payment.gym_id==gym.id)) or 0,
                      "suspended":gym.suspended,"plan":plan.name if plan else "Trial",
                      "ends":str(subscription.ends) if subscription else ""})
    return items

@router.get("/admin/gyms/{gid}")
def admin_gym_detail(gid:int,_=Depends(master),db=Depends(get_db)):
    gym=db.get(Gym,gid)
    if not gym:raise HTTPException(404,"Gym not found")
    profile=db.scalar(select(GymProfile).where(GymProfile.gym_id==gid))
    subscription=db.scalar(select(GymSub).where(GymSub.gym_id==gid))
    plan=db.get(SubPlan,subscription.plan_id) if subscription and subscription.plan_id else None
    members=list(db.scalars(select(Member).where(Member.gym_id==gid)))
    today_value=today();payments=db.scalars(select(Payment).where(Payment.gym_id==gid))
    visits=db.scalar(select(func.count()).select_from(Attendance).where(Attendance.gym_id==gid)) or 0
    sheet=db.scalar(select(Sheet).where(Sheet.gym_id==gid))
    return {"id":gym.id,"public_id":gym.public_id,"name":gym.name,"suspended":gym.suspended,
            "owners":[{"email":u.email,"role":u.role} for u in db.scalars(select(User).where(User.gym_id==gid,User.role=="OWNER"))],
            "profile":{"owner_name":profile.owner_name,"contact_phone":profile.contact_phone,"contact_email":profile.contact_email,
                       "address":profile.address,"city":profile.city,"state":profile.state,"postal_code":profile.postal_code,
                       "website":profile.website,"opening_hours":profile.opening_hours} if profile else {},
            "settings":{"whatsapp_enabled":gym.wa_on,"calls_enabled":gym.call_on,"automations_paused":gym.paused,
                        "quiet_hours":[gym.q_start,gym.q_end],"inactive_days":gym.inactive_days},
            "subscription":{"plan":plan.name if plan else "Trial","ends":str(subscription.ends) if subscription else "",
                           "status":"ACTIVE" if subscription and subscription.ends>=today_value else "TRIAL/EXPIRED"},
            "metrics":{"members":len(members),"active_members":sum(m.expiry>=today_value for m in members),
                       "expired_members":sum(m.expiry<today_value for m in members),
                       "revenue":sum(p.amount for p in payments),"checkins":visits,
                       "member_tickets":db.scalar(select(func.count()).select_from(GymMemberTicket).where(GymMemberTicket.gym_id==gid)) or 0},
            "integrations":{"sheets_configured":bool(sheet),"last_sheet_sync":str(sheet.last_sync or "") if sheet else "",
                            "gym_whatsapp_configured":db.scalar(select(func.count()).select_from(GymWA).where(GymWA.gym_id==gid))>0},
            "branches":[{"id":branch.id,"name":branch.name,"address":branch.address} for branch in db.scalars(select(Branch).where(Branch.gym_id==gid))]}

@router.post("/import")
def imp(b:MemberImport,g=Depends(owner),db=Depends(get_db)):
    ok,bad=preview_import(db,g,b.csv)
    if b.confirm and ok:
        check_limit(db,g,len(ok))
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
        check_limit(db,g,len(ok))
        for n,ph,pl,jd,ex,am in ok:new_member(db,g.id,n,ph,pl,am,False,False,jd).expiry=ex
        db.commit()
    return {"valid":len(ok),"invalid":bad[:50],"imported":len(ok) if confirm else 0,
            "preview":[{"name":n,"phone":ph[:2]+"******"+ph[-2:],"plan":pl,"amount":am,"join_date":str(jd),"expiry":str(ex)}
                       for n,ph,pl,jd,ex,am in ok[:25]]}
@router.post("/public/join/{pid}")
def join(pid:str,b:PublicJoin,db=Depends(get_db)):
    g=db.scalar(select(Gym).where(Gym.public_id==pid))
    if not g or g.suspended or b.plan not in PLANS:raise HTTPException(404,"Invalid link")
    rl("join"+pid+phone_of(b.phone),3,3600)
    db.add(Enq(gym_id=g.id,name=b.name.strip()[:80],phone=phone_of(b.phone),plan=b.plan,cw=b.cw,cc=b.cc));notify(db,g.id,f"New join request: {b.name}","INFO");db.commit();return {"ok":True}
@router.get("/enquiries")
def enqs(g=Depends(owner),db=Depends(get_db)):return [{"id":e.id,"name":e.name,"plan":e.plan,"cw":e.cw,"cc":e.cc} for e in db.scalars(select(Enq).where(Enq.gym_id==g.id,Enq.status=="PENDING"))]
def enq_of(db,g,i):
    e=db.get(Enq,i)
    if not e or e.gym_id!=g.id or e.status!="PENDING":raise HTTPException(404)
    return e
@router.post("/enquiries/{i}/approve")
def approve(i:int,b:EnquiryApproval,g=Depends(owner),db=Depends(get_db)):
    e=enq_of(db,g,i);check_limit(db,g)
    if db.scalar(select(Member.id).where(Member.gym_id==g.id,Member.phone==e.phone)):raise HTTPException(400,"Already a member")
    new_member(db,g.id,e.name,e.phone,e.plan,b.amount,e.cw,e.cc);e.status="APPROVED";db.commit();return {"ok":True}
@router.post("/enquiries/{i}/reject")
def reject(i:int,g=Depends(owner),db=Depends(get_db)):
    enq_of(db,g,i).status="REJECTED";db.commit();return {"ok":True}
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
def qr_gym(db,t):
    q=db.scalar(select(Qr).where(Qr.token==t,Qr.active==True))
    if not q:raise HTTPException(404,"Invalid or revoked QR")
    return db.get(Gym,q.gym_id)
def find(db,g,phone):
    m=db.scalar(select(Member).where(Member.gym_id==g.id,Member.phone==phone_of(phone)))
    if not m:raise HTTPException(404,"Number not registered at this gym")
    return m
@router.post("/scan/{t}/otp")
def otp(t:str,b:PhoneInput,db=Depends(get_db)):
    g=qr_gym(db,t);m=find(db,g,b.phone);rl("otp"+m.phone,3,600);c=f"{secrets.randbelow(10**6):06d}"
    db.add(Otp(gym_id=g.id,phone=m.phone,code=hashlib.sha256(c.encode()).hexdigest(),exp=now()+dt.timedelta(minutes=5)));db.commit()
    if os.getenv("OTP_MOCK","1")=="1":return {"otp":c,"note":"dev mode: OTP shown here. Set OTP_MOCK=0 to send via WhatsApp"}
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
def scan_ok(t:str,b:ScanApproval,background_tasks:BackgroundTasks,db=Depends(get_db)):
    g=qr_gym(db,t)
    try:
        mid,gid,exp,sig=b.session.split(".");assert hmac.compare_digest(sig,sign(f"{mid}.{gid}.{exp}")) and int(exp)>time.time() and int(gid)==g.id
    except Exception:raise HTTPException(401,"Session invalid for this gym")
    m=db.get(Member,int(mid))
    if m.expiry<today():raise HTTPException(400,"Membership expired")
    if not db.scalar(select(Attendance.id).where(Attendance.member_id==m.id,Attendance.day==today())):db.add(Attendance(gym_id=g.id,member_id=m.id,day=today()))
    m.last_visit=today()
    for j in db.scalars(select(Job).where(Job.member_id==m.id,Job.purpose=="INACT",Job.status.in_(("PENDING","RETRYING")))):j.status="CANCELLED"
    record_audit(db,actor_role="MEMBER",gym_id=g.id,action="ATTENDANCE_RECORDED",entity="member",entity_id=m.id,after={"day":str(today()),"source":"qr"})
    db.commit();background_tasks.add_task(sync_for_gym,g.id);emit("CHECKIN",gym_id=g.id,member_id=m.id,gym=g.name,public_id=g.public_id,member=m.name,phone=mask(m.phone),detail=str(today()));return {"ok":True,"name":m.name}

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
# ---- Google Sheets (service account; owner shares sheet with its email) ----
def _tok():
    raw=os.getenv("GOOGLE_SA_JSON")
    if not raw:return None
    from google.oauth2 import service_account;from google.auth.transport.requests import Request as R
    info=json.loads(raw if raw.strip().startswith("{") else open(raw).read())
    c=service_account.Credentials.from_service_account_info(info,scopes=["https://www.googleapis.com/auth/spreadsheets"]);c.refresh(R());return c.token,info["client_email"]
def sync(db,g):
    s=db.scalar(select(Sheet).where(Sheet.gym_id==g.id))
    if not s:return
    try:
        t=_tok()
        if not t:s.error="MOCK: server has no GOOGLE_SA_JSON"
        else:
            H={"Authorization":"Bearer "+t[0]}
            for tab,kind in(("Members","members"),("Payments","payments"),("Attendance","attendance")):
                head,rows=table(db,g,kind);base=f"https://sheets.googleapis.com/v4/spreadsheets/{s.sheet_id}/values/{tab}"
                requests.post(base+":clear",headers=H,timeout=20).raise_for_status()
                requests.put(base+"!A1?valueInputOption=RAW",headers=H,json={"values":[head]+rows},timeout=30).raise_for_status()
            s.error=""
    except Exception as e:s.error=str(e)[:200]
    s.last_sync=now();db.commit()
def sync_for_gym(gym_id):
    with SL() as db:
        gym=db.get(Gym,gym_id)
        if gym:sync(db,gym)
def sync_due(db,g):
    s=db.scalar(select(Sheet).where(Sheet.gym_id==g.id))
    if s and (not s.last_sync or now()-s.last_sync>dt.timedelta(minutes=15)):sync(db,g)
@router.put("/sheets")
def sheet_set(b:SheetConfig,g=Depends(owner),db=Depends(get_db)):
    s=db.scalar(select(Sheet).where(Sheet.gym_id==g.id))
    if s:s.sheet_id=b.sheet_id.strip()
    else:db.add(Sheet(gym_id=g.id,sheet_id=b.sheet_id.strip()))
    db.commit();return {"ok":True}
@router.get("/sheets")
def sheet_get(g=Depends(owner),db=Depends(get_db)):
    s=db.scalar(select(Sheet).where(Sheet.gym_id==g.id));t=None
    try:t=_tok()
    except Exception:pass
    return {"sheet_id":s.sheet_id if s else "","last_sync":str(s.last_sync or "") if s else "","error":s.error if s else "","service_email":t[1] if t else ""}
@router.post("/sheets/sync")
def sheet_now(g=Depends(owner),db=Depends(get_db)):sync(db,g);return {"ok":True}
@pages.get("/scan/{t}")
def sp(t:str):return FileResponse(ST+"/scan.html")
@pages.get("/join/{pid}")
def jp(pid:str):return FileResponse(ST+"/join.html")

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

# ---- n8n bridge (all endpoints need the shared secret header) ----
def secret_ok(req):
    s=os.getenv("N8N_SECRET","")
    if not s or not hmac.compare_digest(req.headers.get("x-gympilot-secret",""),s):raise HTTPException(401,"Bad secret")


@router.post("/n8n/event")
def n8n_event(b:N8nEventIn,req:Request,db=Depends(get_db)):
    secret_ok(req)
    gym=db.scalar(select(Gym).where(Gym.public_id==b.public_id))
    if not gym:raise HTTPException(404,"Gym not found")
    existing=db.scalar(select(IntegrationEvent).where(IntegrationEvent.event_id==b.event_id))
    if existing:
        if existing.gym_id!=gym.id:raise HTTPException(409,"Event ID already belongs to another gym")
        return {"ok":True,"duplicate":True,"id":existing.id}
    member=db.get(Member,b.member_id) if b.member_id else None
    if b.member_id and (not member or member.gym_id!=gym.id):raise HTTPException(404,"Member not found")
    event=IntegrationEvent(event_id=b.event_id,gym_id=gym.id,member_id=member.id if member else None,
                           event_type=b.event_type,member_name=member.name if member else b.member.strip(),
                           phone=b.phone.strip(),detail=b.detail.strip())
    db.add(event);db.commit();db.refresh(event)
    return {"ok":True,"id":event.id}


@router.post("/n8n/callback")
def n8n_cb(b:N8nJobCallback,req:Request,db=Depends(get_db)):
    secret_ok(req);j=db.get(Job,b.job_id)
    if not j or j.kind=="CALL" or j.provider not in("n8n","n8n-dispatching"):raise HTTPException(404,"No n8n-dispatched job")
    if j.status in("SENT","FAILED","CANCELLED","SKIPPED"):return {"ok":True,"duplicate":True}
    if j.status not in("DISPATCHING","DISPATCHED"):raise HTTPException(404,"No dispatched job")
    if b.status=="SENT":
        j.status="SENT"
        if b.provider_id:j.provider="n8n:"+b.provider_id
        j.provider_status="sent";j.error=""
        j.dispatched_at=j.dispatched_at or now()
    else:
        j.tries+=1;j.error=b.error[:200];j.status="FAILED" if j.tries>=3 else "RETRYING";j.run_at=now()+dt.timedelta(minutes=5*2**j.tries)
        j.provider_status="failed"
    db.commit()
    if j.status=="FAILED":
        g=db.get(Gym,j.gym_id);m=db.get(Member,j.member_id);emit("JOB_FAILED",gym_id=g.id,member_id=m.id,gym=g.name,public_id=g.public_id,member=m.name,phone=mask(m.phone),detail=f"{j.kind} {j.purpose}: {j.error}");notify(db,g.id,f"{j.kind} {j.purpose} to {m.name} failed: {j.error}","ALERT");db.commit()
    return {"ok":True}
@router.post("/n8n/optout")
def n8n_optout(b:N8nOptOut,req:Request,db=Depends(get_db)):   # e.g. IVR "press 3"
    secret_ok(req);g=db.scalar(select(Gym).where(Gym.public_id==b.public_id))
    m=db.scalar(select(Member).where(Member.gym_id==g.id,Member.phone==phone_of(b.phone))) if g else None
    if not m:raise HTTPException(404)
    m.opted_out=True
    for j in db.scalars(select(Job).where(Job.member_id==m.id,Job.status.in_(("PENDING","RETRYING")))):j.status="CANCELLED"
    db.commit();return {"ok":True}
@router.get("/n8n/report")
def n8n_report(req:Request,db=Depends(get_db)):
    secret_ok(req);t=today();out=[]
    for g in db.scalars(select(Gym)):
        ms=list(db.scalars(select(Member).where(Member.gym_id==g.id)));u=db.scalar(select(User).where(User.gym_id==g.id))
        out.append({"name":g.name,"public_id":g.public_id,"owner_email":u.email if u else "","total":len(ms),"active":sum(m.expiry>=t for m in ms),"expired":sum(m.expiry<t for m in ms),
          "expiring7":sum(0<=(m.expiry-t).days<=7 for m in ms),"inactive":sum(m.expiry>=t and (t-(m.last_visit or m.join_date)).days>=g.inactive_days for m in ms),
          "collection_today":sum(p.amount for p in db.scalars(select(Payment).where(Payment.gym_id==g.id,Payment.paid_on==t)))})
    return {"gyms":out}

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
def mail(to,subj,body,att=None):
    h=os.getenv("SMTP_HOST")
    if not h:print("MAIL not configured:",subj);return False
    import smtplib;from email.message import EmailMessage
    m=EmailMessage();m["From"]=os.getenv("SMTP_FROM");m["To"]=to;m["Subject"]=subj;m.set_content(body)
    if att:m.add_attachment(att[1],maintype="application",subtype="pdf",filename=att[0])
    with smtplib.SMTP(h,int(os.getenv("SMTP_PORT","587"))) as s:
        s.starttls();s.login(os.getenv("SMTP_USER"),os.getenv("SMTP_PASS"));s.send_message(m)
    return True
@router.post("/auth/forgot")
def forgot(b:PasswordResetRequest,db=Depends(get_db)):
    throttle("fg"+b.email);u=db.scalar(select(User).where(User.email==b.email));out={"ok":True}
    if u:
        t=secrets.token_urlsafe(24);db.add(ResetTok(user_id=u.id,h=sha(t),exp=now()+dt.timedelta(minutes=30)));db.commit()
        try:mail(u.email,"GymPilot password reset",f"Reset link (valid 30 min): {os.getenv('PUBLIC_URL','')}/?reset={t}")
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
    return g,m
@router.post("/me/otp")
def me_otp(b:MemberOtpRequest,db=Depends(get_db)):
    g,m=me_find(db,b.public_id,b.phone);rl("me"+m.phone,3,600);c=f"{secrets.randbelow(10**6):06d}"
    db.add(Otp(gym_id=g.id,phone=m.phone,code=sha(c),exp=now()+dt.timedelta(minutes=5)));db.commit()
    if os.getenv("OTP_MOCK","1")=="1":return {"otp":c}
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
        return member,gym
    except (ValueError,TypeError):
        raise HTTPException(401,"Member session invalid or expired")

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
@router.post("/webhooks/whatsapp")
async def wa_hook(req:Request,db=Depends(get_db)):
    body=await req.body();sec=os.getenv("WA_APP_SECRET","")
    if not sec or not hmac.compare_digest("sha256="+hmac.new(sec.encode(),body,hashlib.sha256).hexdigest(),req.headers.get("x-hub-signature-256","")):raise HTTPException(403,"Bad signature")
    for ent in json.loads(body).get("entry",[]):
        for ch in ent.get("changes",[]):
            for st in ch.get("value",{}).get("statuses",[]):
                j=db.scalar(select(Job).where(Job.provider.endswith(":"+st.get("id","~"))))
                if not j:continue
                if st.get("status")=="failed":
                    j.status="FAILED";j.error=((st.get("errors") or [{}])[0].get("title") or "failed")[:200];notify(db,j.gym_id,f"WhatsApp delivery failed: {j.error}","ALERT")
                elif st.get("status") in("delivered","read"):j.error=st["status"]
    db.commit();return {"ok":True}
@router.post("/webhooks/call")
async def call_hook(req:Request,db=Depends(get_db)):
    content_type=req.headers.get("content-type","").split(";",1)[0].strip().lower()
    try:
        if content_type=="application/json":
            payload=await req.json()
            if not isinstance(payload,dict):raise HTTPException(400,"Invalid callback payload")
        elif content_type in("application/x-www-form-urlencoded","multipart/form-data"):
            form=await req.form()
            payload={key:value for key,value in form.items()}
        else:
            raise HTTPException(415,"Unsupported callback content type")
    except (ValueError,UnicodeDecodeError):
        raise HTTPException(400,"Invalid callback payload") from None
    fields={str(key).casefold():value for key,value in payload.items()}
    call_sid=str(fields.get("callsid","")).strip()
    status=str(fields.get("status","")).strip().casefold()
    if not call_sid or not status:raise HTTPException(400,"CallSid and Status are required")

    token=req.query_params.get("token","")
    signed_job_id=None
    if token:
        try:signed_job_id=int(token.split(".",1)[0])
        except (TypeError,ValueError):raise HTTPException(403,"Invalid callback token") from None
        if not valid_exotel_callback_token(token,signed_job_id):raise HTTPException(403,"Invalid callback token")
    else:
        # Accept the previous shared-secret URL only for calls already in flight during rollout.
        configured_secret=os.getenv("EXOTEL_WEBHOOK_SECRET","")
        legacy_secret=req.query_params.get("secret","")
        if not configured_secret or not hmac.compare_digest(legacy_secret,configured_secret):
            raise HTTPException(403,"Invalid callback token")

    job=db.scalar(select(Job).where(Job.provider=="exotel:"+call_sid))
    if not job or (signed_job_id is not None and job.id!=signed_job_id):
        raise HTTPException(404,"Call SID not found")
    if job.kind!="CALL":raise HTTPException(404,"Call SID not found")
    if job.status!="DISPATCHED":
        return {"ok":True,"duplicate":True,"status":job.status}

    in_progress_statuses={"initiated","queued","ringing","in-progress","in_progress"}
    successful_statuses={"completed"}
    failed_statuses={"failed","busy","no-answer","canceled","cancelled"}
    if status in in_progress_statuses:
        job.provider_status=status
    elif status in successful_statuses:
        job.status="SENT"
        job.provider_status=status
        job.error=""
    elif status in failed_statuses:
        job.provider_status=status
        job.error=f"Exotel call {status}"
        if job.tries<2:
            job.tries+=1
            job.status="RETRYING"
            job.run_at=now()+dt.timedelta(hours=1)
        else:
            job.status="FAILED"
            notify(db,job.gym_id,f"Call failed ({status})","ALERT")
    else:
        job.provider_status=status[:80]
        db.commit()
        return {"ok":True,"ignored":True,"status":status}
    db.commit()
    return {"ok":True,"status":job.status}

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
    try:mail(u.email,"Verify your GymPilot email",f"Verify: {os.getenv('PUBLIC_URL','')}/?verify={t}")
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
def wa_cfg(gid):
    with SL() as s:
        r=s.scalar(select(GymWA).where(GymWA.gym_id==gid))
        return (_fernet().decrypt(r.token.encode()).decode(),r.phone_number_id,r.template) if r else None   # decrypt error -> job fails (never falls back to another number)
@router.put("/whatsapp")
def wa_set(b:WhatsAppConfig,g=Depends(owner),db=Depends(get_db)):
    if os.getenv("WA_SKIP_CHECK")!="1":
        try:requests.get(f"https://graph.facebook.com/v23.0/{b.phone_number_id.strip()}",params={"fields":"display_phone_number"},headers={"Authorization":"Bearer "+b.token.strip()},timeout=15).raise_for_status()
        except Exception:raise HTTPException(400,"Meta rejected these credentials")
    enc=_fernet().encrypt(b.token.strip().encode()).decode();r=db.scalar(select(GymWA).where(GymWA.gym_id==g.id))
    if r:r.phone_number_id=b.phone_number_id.strip();r.token=enc;r.template=b.template.strip() or "gym_alert"
    else:db.add(GymWA(gym_id=g.id,phone_number_id=b.phone_number_id.strip(),token=enc,template=b.template.strip() or "gym_alert"))
    db.commit();return {"ok":True}
@router.get("/whatsapp")
def wa_get(g=Depends(owner),db=Depends(get_db)):
    r=db.scalar(select(GymWA).where(GymWA.gym_id==g.id))
    return {"using":"gym's own number" if r else "platform number","phone_number_id":r.phone_number_id if r else "","template":r.template if r else ""}   # token never returned
@router.delete("/whatsapp")
def wa_del(g=Depends(owner),db=Depends(get_db)):
    r=db.scalar(select(GymWA).where(GymWA.gym_id==g.id))
    if r:db.delete(r);db.commit()
    return {"ok":True}
