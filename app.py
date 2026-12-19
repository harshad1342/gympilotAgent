import os,re,hmac,hashlib,time,threading,datetime as dt,calendar,requests,uuid
from gympilot_core import runtime
runtime.load_env_file()   # read .env even when started as plain `uvicorn app:app` (values already in the environment win)
from fastapi import FastAPI,Depends,HTTPException,Header,Request
from fastapi.responses import FileResponse,JSONResponse
from fastapi.exceptions import RequestValidationError
from sqlalchemy import select,func,update
from sqlalchemy.orm import Session
from gympilot_core.database import Base,SL,engine,ensure_columns,get_db,now
from gympilot_core import reminders
from gympilot_core.integrations.exotel import service as exotel
from gympilot_core.integrations.exotel.client import ExotelError
from gympilot_core.models import Gym,User,Member,Job,StaffPerm,PlatformStaffPerm,Notif

SECRET=os.getenv("APP_SECRET","change-me")
IST=dt.timedelta(hours=5.5)
today=lambda:(now()+IST).date()
def date_range(start,end,default_days=None):
    if start is None and end is None and default_days is None:return None,None
    end=end or today()
    start=start or end-dt.timedelta(days=default_days or 0)
    if start>end:raise HTTPException(400,"Start date must be on or before end date")
    if (end-start).days>3660:raise HTTPException(400,"Date range cannot exceed 10 years")
    return start,end
def notify(db,gid,text,kind="INFO"):db.add(Notif(gym_id=gid,text=text[:200],kind=kind))
def staff_ok(p,m,path):
    if path in ("/api/dashboard", "/api/workspace") or (path=="/api/members" and m=="GET") or (m=="GET" and re.fullmatch(r"/api/members/\d+",path)):return "view" in p
    if path in("/api/attendance","/api/attendance/export.xlsx") and m=="GET":return "view" in p or "attendance" in p
    if path=="/api/members" and m=="POST":return "add" in p
    if path.endswith("/pay"):return "payments" in p
    if path.endswith("/checkin"):return "attendance" in p
    return False   # deny by default
def add_months(d,n):
    m=d.month-1+n;y=d.year+m//12;m=m%12+1
    return dt.date(y,m,min(d.day,calendar.monthrange(y,m)[1]))
PLANS={"Monthly":1,"Quarterly":3,"Half-Yearly":6,"Yearly":12}
def hp(pw,salt=None):
    salt=salt or os.urandom(8).hex();return salt+"$"+hashlib.pbkdf2_hmac("sha256",pw.encode(),salt.encode(),200000).hex()
def sign(p):return hmac.new(SECRET.encode(),p.encode(),hashlib.sha256).hexdigest()
def cur(authorization:str=Header(None),db:Session=Depends(get_db)):
    try:
        uid,exp,sig=authorization.split()[1].split(".")
        assert hmac.compare_digest(sig,sign(f"{uid}.{exp}")) and int(exp)>time.time()
        usr=db.get(User,int(uid));assert usr
    except Exception:raise HTTPException(401,"Login required")
    return usr
def owner(req:Request,usr:User=Depends(cur),db:Session=Depends(get_db)):
    if usr.role=="STAFF":
        sp=db.scalar(select(StaffPerm).where(StaffPerm.user_id==usr.id))
        if not sp or not staff_ok(sp.perms.split(","),req.method,req.url.path):raise HTTPException(403,"Not allowed for staff")
    elif usr.role!="OWNER":raise HTTPException(403)
    g=db.get(Gym,usr.gym_id)   # gym ALWAYS from server-side identity
    if g.suspended:raise HTTPException(403,"Gym suspended")
    # Platform freeze: with no plan (never bought) or an expired plan every gym API is refused for the owner and staff.
    # Billing (to renew) and the small identity/plan payload the frozen screen needs stay reachable. Data is never touched.
    if not req.url.path.startswith(("/api/subscription","/api/workspace")):extras.require_active_plan(db,g)
    return g
PLATFORM_ROLES={
    "Support":{"support"},
    "Operations":{"analytics","gyms_view","gyms_manage"},
    "Billing":{"gyms_view","plans"},
    "Auditor":{"analytics","gyms_view","audit"},
}
def master_scope(request:Request):
    method=request.method;path=request.url.path
    if path in("/api/admin/analytics","/api/admin/export.xlsx","/api/admin/overview"):return "analytics"
    if path=="/api/admin/audit":return "audit"
    if path=="/api/admin/support" or path.startswith("/api/admin/support/") or re.fullmatch(r"/api/support/\d+/messages",path):return "support"
    if path in("/api/admin/plans","/api/admin/subscribe") or re.fullmatch(r"/api/admin/plans/\d+",path):
        return "plans"
    if path in("/api/admin/gyms","/api/admin/integrations") or re.fullmatch(r"/api/admin/gyms/\d+",path):return "gyms_view"
    if re.fullmatch(r"/api/admin/gyms/\d+/(toggle|subscribe)",path):return "gyms_manage" if path.endswith("/toggle") else "plans"
    return ""
def master(request:Request,usr:User=Depends(cur),db:Session=Depends(get_db)):
    if usr.role=="MASTER":return usr
    if usr.role!="MASTER_STAFF":raise HTTPException(403)
    access=db.scalar(select(PlatformStaffPerm).where(PlatformStaffPerm.user_id==usr.id))
    scope=master_scope(request) if request else ""
    if not access or not scope or scope not in access.perms.split(","):raise HTTPException(403,"Platform role does not allow this action")
    return usr
def platform_owner(usr:User=Depends(cur)):
    if usr.role!="MASTER":raise HTTPException(403,"Project owner access required")
    return usr
def phone_of(v):
    p="".join(c for c in v if c.isdigit());return "91"+p if len(p)==10 else p
def site_url(req:Request):
    return runtime.site_url(req)   # local: this computer's address; deployed: PUBLIC_URL

# ---------- agent ----------
def scan(db,g):
    """Queue reminders for one gym. Rules live in gympilot_core.reminders (unit tested).

    * expiry: WhatsApp 2 days before and on the expiry day (configurable); nothing after expiry
    * inactivity: WhatsApp + call at inactive_days (default 7), WhatsApp follow-up at twice that
    """
    if g.paused or g.suspended:return
    t=today()
    for m in db.scalars(select(Member).where(Member.gym_id==g.id,Member.opted_out==False)):
        for purpose,ref,text,kinds in reminders.plan_for_member(t,m.expiry,m.last_visit or m.join_date,g.inactive_days,m.consent_wa,m.consent_call,g.wa_on,g.call_on):
            for kind in kinds:
                ok=(m.consent_wa and g.wa_on) if kind=="WA" else (m.consent_call and g.call_on)
                key=f"{kind}:{purpose}:{m.id}:{ref}"
                if ok and not db.scalar(select(Job.id).where(Job.gym_id==g.id,Job.key==key)):
                    db.add(Job(gym_id=g.id,member_id=m.id,kind=kind,purpose=purpose,ref=ref,key=key,text=text))
    db.commit()
def send_wa(m,g,text,template=None,params=None,lang="en"):
    return wa_post(g.id,m.phone,params or [m.name,g.name,text],template,lang)
class WANotConnected(Exception):pass
WA_ALERT="WhatsApp reminders are not being sent: connect your own WhatsApp number in Automations."
def wa_usable(gid):return extras.wa_ready(gid) or (os.getenv("ALLOW_PLATFORM_CHANNELS")=="1" and bool(os.getenv("WA_TOKEN") and os.getenv("WA_PHONE_ID")))
def wa_post(gym_id,phone,params,template=None,lang="en"):
    """Send through THIS gym's own WhatsApp number only. There is no GymPilot number to fall back to
    (set ALLOW_PLATFORM_CHANNELS=1 for a single-tenant/self-hosted setup, WA_MOCK=1 for local development)."""
    cfg=extras.wa_cfg(gym_id)
    if not cfg and os.getenv("ALLOW_PLATFORM_CHANNELS")=="1" and os.getenv("WA_TOKEN") and os.getenv("WA_PHONE_ID"):
        cfg=(os.getenv("WA_TOKEN"),os.getenv("WA_PHONE_ID"),os.getenv("WA_TEMPLATE","gym_alert"))
    if not cfg:
        if os.getenv("WA_MOCK")=="1":return "mock"
        raise WANotConnected("Connect your own WhatsApp number in Automations to send messages")
    tk,pid,tpl=cfg
    r=requests.post(f"https://graph.facebook.com/v23.0/{pid}/messages",headers={"Authorization":"Bearer "+tk},timeout=20,json={"messaging_product":"whatsapp","to":phone,"type":"template","template":{"name":template or tpl,"language":{"code":lang},"components":[{"type":"body","parameters":[{"type":"text","text":x} for x in params]}]}})
    r.raise_for_status();return "meta:"+r.json()["messages"][0]["id"]
def wa_template_for(j,m,g):
    """(template, params) for a job. Expiry reminders use WA_TEMPLATE_REMINDER when it is set."""
    lang=voice.language(m.language)
    approved=[x.strip() for x in os.getenv("WA_TEMPLATE_LANGUAGES","").split(",")]
    local=voice.wa_message(j.purpose,lang,m.name,g.name,m.expiry) if lang in approved else None
    if local:return local[0],local[1],lang
    tpl=os.getenv("WA_TEMPLATE_REMINDER","").strip()
    if j.purpose=="EXP" and tpl and m.amount:
        return tpl,reminders.reminder_params(m.name,m.plan,m.expiry,today(),m.amount,g.name)
    return None,None
mask=lambda p:p[:2]+"******"+p[-2:]
def queue(db,g,m,purpose,text,ref=""):
    if g.wa_on and m.consent_wa and not m.opted_out:
        key=f"WA:{purpose}:{m.id}:{ref}"
        if not db.scalar(select(Job.id).where(Job.gym_id==g.id,Job.key==key)):db.add(Job(gym_id=g.id,member_id=m.id,kind="WA",purpose=purpose,ref=ref,key=key,text=text))
_lg={}
def throttle(k):
    t=time.time();l=[x for x in _lg.get(k,[]) if t-x<300]
    if len(l)>=8:raise HTTPException(429,"Too many attempts, wait 5 minutes")
    _lg[k]=l+[t]
def run_jobs(db,g):
    hour=(now()+IST).hour
    if os.getenv("GLOBAL_PAUSE")=="1" or g.paused or g.suspended or not extras.gym_verified(db,g):return
    call_cutoff=now()-dt.timedelta(minutes=15)
    stale_calls=list(db.scalars(select(Job).where(
        Job.gym_id==g.id,Job.kind=="CALL",Job.status=="DISPATCHING",
        Job.dispatch_started_at<call_cutoff,
    )))
    for job in stale_calls:
        job.status="FAILED"
        job.provider_status="dispatch_outcome_unknown"
        job.error="Dispatch outcome unknown after worker interruption; manual review required."
        notify(db,g.id,f"Call job {job.id} has an unknown dispatch outcome and needs review.","ALERT")
    if stale_calls:db.commit()
    job_ids=list(db.scalars(select(Job.id).where(
        Job.gym_id==g.id,Job.status.in_(("PENDING","RETRYING")),Job.run_at<=now(),
    ).order_by(Job.id)))
    for job_id in job_ids:
        j=db.get(Job,job_id)
        if not j or j.status not in("PENDING","RETRYING"):continue
        m=db.get(Member,j.member_id)
        # fail closed: re-check everything right before sending
        stale=reminders.job_is_stale(j.purpose,j.ref,m.expiry,m.last_visit or m.join_date,today())
        consent=m.consent_wa if j.kind=="WA" else m.consent_call
        # a member who already answered us (WhatsApp reply / call outcome) is not phoned afterwards
        answered=j.kind=="CALL" and m.last_response_at is not None and m.last_response_at>=j.created
        if m.opted_out or not consent or stale or answered or (j.kind=="CALL" and not g.call_on):
            j.status="SKIPPED"
            j.error="expired/renewed/visited/opted-out/no consent" if not answered else "member already responded"
            db.commit();continue
        if j.kind!="CALL" and not(g.q_start<=hour<g.q_end):continue
        if j.kind=="WA" and not wa_usable(g.id):   # no own number: skip with a reason instead of using anyone else's
            j.status="SKIPPED";j.error="WhatsApp number not connected"
            if not db.scalar(select(Notif.id).where(Notif.gym_id==g.id,Notif.text==WA_ALERT,Notif.read==False)):notify(db,g.id,WA_ALERT,"ALERT")
            db.commit();continue
        if j.kind=="CALL":   # this gym's own account, hours and limits
            try:exotel.check_allowed(db,g,m,j)
            except exotel.CallBlocked as blocked:
                if not blocked.retry_later:
                    j.status="SKIPPED";j.error=str(blocked)[:200]
                    exotel.alert_owner(db,g.id,f"Calls are being skipped: {blocked}. Open Calling to fix this.")
                    db.commit()
                continue
        claim_provider="exotel-dispatching" if j.kind=="CALL" else "direct-dispatching"
        claim_time=now()
        claimed=db.execute(update(Job).where(
            Job.id==job_id,Job.gym_id==g.id,Job.status.in_(("PENDING","RETRYING")),
            Job.run_at<=claim_time,
        ).values(status="DISPATCHING",provider=claim_provider,dispatch_started_at=claim_time))
        if claimed.rowcount!=1:
            db.rollback()
            continue
        db.commit()
        j=db.get(Job,job_id)
        try:
            if j.kind=="CALL":
                result=exotel.dispatch(db,g,m,j,SECRET)
                db.execute(update(Job).where(Job.id==job_id,Job.status=="DISPATCHING").values(
                    provider="exotel:"+result.sid,status="DISPATCHED",dispatched_at=now(),
                    provider_status=result.status,
                ))
            else:
                provider=send_wa(m,g,j.text,*wa_template_for(j,m,g))
                db.execute(update(Job).where(Job.id==job_id,Job.status=="DISPATCHING").values(
                    provider=provider,status="SENT",dispatched_at=now(),provider_status="sent",
                ))
        except Exception as e:
            db.refresh(j)
            if j.status!="DISPATCHING":
                continue
            limit=3
            if j.kind=="CALL":
                known=isinstance(e,(exotel.CallBlocked,ExotelError))
                j.error=str(e)[:200] if known else "Exotel dispatch failed"
                j.provider=""
                # an unexpected error may have happened after dialling: never redial automatically
                if not known or getattr(e,"kind","")=="unknown":
                    j.status="FAILED";j.provider_status="dispatch_outcome_unknown"
                    j.error="Exotel may have accepted the call; outcome unknown. Manual review required."
                    notify(db,g.id,f"Call job {j.id} has an unknown dispatch outcome and needs review.","ALERT")
                    db.commit()
                    continue
                j.provider_status="dispatch_failed"
                if getattr(e,"kind","")=="auth" or (isinstance(e,exotel.CallBlocked) and not e.retry_later):
                    j.status="FAILED";db.commit();continue
                limit=exotel.max_retries(db,g.id)+1
            else:j.error=str(e)[:200]
            j.tries+=1
            j.status="FAILED" if j.tries>=limit else "RETRYING";j.run_at=now()+dt.timedelta(minutes=5*2**j.tries)
            if j.status=="FAILED":notify(db,g.id,f"{j.kind} {j.purpose} to {m.name} failed: {j.error}","ALERT")
        db.commit()
def worker():
    while True:
        try:
            with SL() as db:
                for g in list(db.scalars(select(Gym))):
                    try:
                        extras.subscription_reminders(db,g)
                        if extras.gym_frozen(db,g.id):continue   # frozen gym: no WhatsApp, calls, reports or Drive sync until it renews
                        scan(db,g);run_jobs(db,g);extras.monthly_due(db,g);extras.report_due(db,g);drive.run_due(db,g)
                    except Exception as e:   # one gym failing must never stop the others
                        db.rollback();print("worker gym",g.id,e)
        except Exception as e:print("worker",e)
        time.sleep(60)

app=FastAPI(title="GymPilot")
FIELD_LABELS={"price":"Price","name":"Name","gym_id":"Gym ID","plan_id":"Plan","months":"Months","billing_cycle":"Billing cycle","email":"Email","password":"Password"}
@app.exception_handler(RequestValidationError)
async def validation_message(request:Request,exc:RequestValidationError):
    """Return validation problems as readable text. A list of objects in `detail` used to reach the browser as "[object Object]"."""
    errors=[]
    for e in exc.errors():
        field=next((str(x) for x in reversed(e.get("loc",())) if x not in("body","query","path") and not isinstance(x,int)),"")
        msg=str(e.get("msg","Invalid value")).removeprefix("Value error, ")
        errors.append({"field":field,"message":msg})
    text="; ".join((f"{FIELD_LABELS.get(x['field'],x['field'].replace('_',' ').capitalize())}: " if x["field"] else "")+x["message"] for x in errors) or "Invalid request"
    return JSONResponse(status_code=422,content={"detail":text,"errors":errors})
@app.on_event("startup")
def boot():
    mode=runtime.explicit_env() or "auto (localhost/private address = local, public domain = production)"
    print(f"GymPilot environment: {mode}. "+("Payments are SIMULATED." if runtime.explicit_env()=="local" else ""))
    if runtime.explicit_env()=="local" and os.getenv("RENDER"):print("WARNING: APP_ENV=local on a hosted server: payments are simulated. Set APP_ENV=production.")
    if engine.dialect.name!="sqlite" and (SECRET in("change-me","replace-with-a-random-secret") or len(SECRET)<32):
        raise RuntimeError("Set APP_SECRET to a random value of at least 32 characters")
    if os.getenv("AUTO_CREATE","1")=="1":
        Base.metadata.create_all(engine)   # production: AUTO_CREATE=0 and use Alembic
        added=ensure_columns(engine)       # additive upgrade for databases created by older versions
        if added:print("added columns:",", ".join(added))
    e,p=os.getenv("MASTER_EMAIL","").strip(),os.getenv("MASTER_PASSWORD","")
    with SL() as db:
        if e and p:
            m=db.scalar(select(User).where(User.email==e))
            if not m:
                db.add(User(email=e,pw=hp(p),role="MASTER"));db.commit()
            elif m.role=="MASTER" and not hmac.compare_digest(hp(p,m.pw.split("$")[0]),m.pw):
                # the environment is the source of truth for the platform owner: re-sync after a password change
                m.pw=hp(p);db.commit();print("MASTER password synced from environment")
        else:
            print("MASTER_EMAIL / MASTER_PASSWORD not set: platform owner login is unavailable")
        extras.seed_plans(db)
        converted=extras.convert_plans_to_cycles(db)   # v9: every plan is either monthly or yearly (idempotent)
        if converted:print(f"v9 clean-up: {converted} plan(s) converted to a single billing cycle (see the audit log)")
        trials,limited=extras.purge_free_trials(db)   # v8: no free trial, unlimited members (idempotent)
        if trials or limited:print(f"v8 clean-up: removed {trials} free-trial record(s); {limited} plan(s) made unlimited")
    if os.getenv("WORKER","1")=="1":threading.Thread(target=worker,daemon=True).start()
@app.get("/")
def home():return FileResponse(os.path.join(os.path.dirname(__file__),"static","index.html"))
for page_path in(
    "/overview","/members","/attendance","/qr","/support","/billing","/platform",
    "/platform/gyms","/platform/plans","/platform/staff","/platform/audit","/platform/users",
    "/import","/reports","/automations","/integrations","/analytics","/voice","/earnings","/team","/alerts",
    "/security","/profile","/calling",
):
    app.add_api_route(page_path,home,methods=["GET"],include_in_schema=False)
@app.api_route("/media/{name}",methods=["GET","HEAD"],include_in_schema=False)
def media(name:str):
    path=os.path.join(os.path.dirname(__file__),"static","media",name)
    if name not in("gym-bg.mp4","gym-bg.jpg") or not os.path.isfile(path):raise HTTPException(404)
    return FileResponse(path,headers={"Cache-Control":"public, max-age=86400"})
@app.get("/health")
def health():return {"ok":True}
def user_permissions(usr,db):
    if usr.role=="MASTER":
        return sorted({permission for permissions in PLATFORM_ROLES.values() for permission in permissions}|{"staff"})
    if usr.role=="MASTER_STAFF":
        access=db.scalar(select(PlatformStaffPerm).where(PlatformStaffPerm.user_id==usr.id))
        return access.perms.split(",") if access else []
    if usr.role=="STAFF":
        access=db.scalar(select(StaffPerm).where(StaffPerm.user_id==usr.id))
        return access.perms.split(",") if access else []
    return []
def tokres(usr,db):
    p=f"{usr.id}.{int(time.time())+86400}"
    return {"token":p+"."+sign(p),"role":usr.role,"permissions":user_permissions(usr,db)}

import extras
from gympilot_core import drive,growth,insights,voice,gym_photos,admin_data
from gympilot_core.integrations.exotel import routes as exotel_routes,callbacks as exotel_callbacks
from gympilot_core.routes.core import router as core_router

app.include_router(core_router,prefix="/api")
app.include_router(extras.router,prefix="/api")
app.include_router(extras.pages)
app.include_router(drive.router,prefix="/api")
app.include_router(insights.router,prefix="/api")
app.include_router(growth.router,prefix="/api")
app.include_router(gym_photos.router,prefix="/api")
app.include_router(admin_data.router,prefix="/api")
app.include_router(exotel_routes.router,prefix="/api")
app.include_router(exotel_callbacks.router,prefix="/api")
