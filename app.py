import os,re,hmac,hashlib,time,threading,datetime as dt,calendar,requests,uuid
from dataclasses import dataclass
from urllib.parse import urlencode,urlsplit
from fastapi import FastAPI,Depends,HTTPException,Header,Request
from fastapi.responses import FileResponse
from sqlalchemy import select,func,update
from sqlalchemy.orm import Session
from gympilot_core.database import Base,SL,engine,get_db,now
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
    if path=="/api/dashboard" or (path=="/api/members" and m=="GET") or (m=="GET" and re.fullmatch(r"/api/members/\d+",path)):return "view" in p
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
    if path=="/api/admin/plans":
        return "plans"
    if path=="/api/admin/gyms" or re.fullmatch(r"/api/admin/gyms/\d+",path):return "gyms_view"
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
    return (os.getenv("PUBLIC_URL") or str(req.base_url)).rstrip("/")

# ---------- agent ----------
def scan(db,g):
    if g.paused or g.suspended:return
    t=today()
    for m in db.scalars(select(Member).where(Member.gym_id==g.id,Member.opted_out==False)):
        evs=[]
        left=(m.expiry-t).days
        if left in(7,3,1,0,-3):
            evs.append(("EXP",str(m.expiry),f"Hi {m.name}, your {g.name} membership "+("expires today" if left==0 else f"expired {-left} days ago" if left<0 else f"expires in {left} day(s) on {m.expiry}")+". Please renew."))
        last=m.last_visit or m.join_date
        if left>=0 and (t-last).days>=g.inactive_days:
            evs.append(("INACT",str(last),f"Hi {m.name}, we have not seen you at {g.name} for {(t-last).days} days. We miss you, come back soon!"))
        for purpose,ref,text in evs:
            for kind,ok in(("WA",m.consent_wa and g.wa_on),("CALL",m.consent_call and g.call_on)):
                key=f"{kind}:{purpose}:{m.id}:{ref}"
                if ok and not db.scalar(select(Job.id).where(Job.gym_id==g.id,Job.key==key)):
                    db.add(Job(gym_id=g.id,member_id=m.id,kind=kind,purpose=purpose,ref=ref,key=key,text=text))
    db.commit()
def send_wa(m,g,text):
    tk,pid,tpl=extras.wa_cfg(g.id) or (os.getenv("WA_TOKEN"),os.getenv("WA_PHONE_ID"),os.getenv("WA_TEMPLATE","gym_alert"))   # gym's own number first
    if not(tk and pid):return "mock"
    r=requests.post(f"https://graph.facebook.com/v23.0/{pid}/messages",headers={"Authorization":"Bearer "+tk},timeout=20,json={"messaging_product":"whatsapp","to":m.phone,"type":"template","template":{"name":tpl,"language":{"code":"en"},"components":[{"type":"body","parameters":[{"type":"text","text":x} for x in(m.name,g.name,text)]}]}})
    r.raise_for_status();return "meta:"+r.json()["messages"][0]["id"]
@dataclass(frozen=True)
class ExotelCallResult:
    sid:str
    status:str
    mock:bool=False


class ExotelDispatchError(Exception):
    def __init__(self,message,outcome_unknown=False):
        super().__init__(message)
        self.outcome_unknown=outcome_unknown


def exotel_callback_token(job_id,issued_at=None):
    secret=os.getenv("EXOTEL_WEBHOOK_SECRET","")
    if not secret:raise ExotelDispatchError("Exotel callback secret is not configured")
    issued_at=issued_at or int(time.time())
    message=f"gympilot:call:{job_id}:{issued_at}"
    signature=hmac.new(secret.encode(),message.encode(),hashlib.sha256).hexdigest()
    return f"{job_id}.{issued_at}.{signature}"


def valid_exotel_callback_token(token,job_id,at=None):
    secret=os.getenv("EXOTEL_WEBHOOK_SECRET","")
    if not secret:return False
    try:
        token_job,issued_text,signature=token.split(".",2)
        issued_at=int(issued_text)
    except (AttributeError,TypeError,ValueError):
        return False
    at=at or int(time.time())
    if token_job!=str(job_id) or issued_at>at+60 or at-issued_at>30*24*60*60:
        return False
    expected=exotel_callback_token(job_id,issued_at).rsplit(".",1)[1]
    return hmac.compare_digest(signature,expected)


def send_call(m,job_id):
    e=[os.getenv(x) for x in("EXOTEL_SID","EXOTEL_KEY","EXOTEL_TOKEN","EXOTEL_CALLER_ID","EXOTEL_FLOW_URL")]
    if not any(e):return ExotelCallResult("","mock",True)
    if not all(e):raise ExotelDispatchError("Exotel credentials are incomplete")
    public_url=os.getenv("PUBLIC_URL","").rstrip("/")
    if urlsplit(public_url).scheme!="https" or not urlsplit(public_url).netloc:
        raise ExotelDispatchError("Exotel requires a public HTTPS callback URL")
    try:
        token=exotel_callback_token(job_id)
        callback=f"{public_url}/api/webhooks/call?{urlencode({'token':token})}"
        response=requests.post(
            f"https://api.exotel.com/v1/Accounts/{e[0]}/Calls/connect.json",
            auth=(e[1],e[2]),
            timeout=20,
            data={
                "From":m.phone,
                "CallerId":e[3],
                "Url":e[4],
                "StatusCallback":callback,
                "StatusCallbackEvents":"terminal",
                "StatusCallbackContentType":"application/json",
            },
        )
    except requests.RequestException:
        raise ExotelDispatchError("Exotel request outcome is unknown",outcome_unknown=True) from None
    if response.status_code>=400:
        raise ExotelDispatchError(
            f"Exotel API returned HTTP {response.status_code}",
            outcome_unknown=response.status_code>=500 or response.status_code==408,
        )
    try:
        call=response.json()["Call"]
        sid=str(call["Sid"]).strip()
        provider_status=str(call.get("Status") or "in-progress").strip().lower()
    except (AttributeError,KeyError,TypeError,ValueError):
        raise ExotelDispatchError("Exotel response did not contain a valid call SID",outcome_unknown=True) from None
    if not sid or len(sid)>128:
        raise ExotelDispatchError("Exotel response did not contain a valid call SID",outcome_unknown=True)
    return ExotelCallResult(sid,provider_status)
def _post(u,p):
    return requests.post(u,json=p,headers={"X-GymPilot-Secret":os.getenv("N8N_SECRET","")},timeout=15)
def n8n_dispatch(j,m,g):
    if j.kind=="CALL":raise ValueError("Call jobs must be dispatched directly through Exotel")
    _post(os.environ["N8N_WEBHOOK_URL"],{"job_id":j.id,"kind":j.kind,"purpose":j.purpose,"name":m.name.split()[0],"phone":m.phone,"text":j.text,"gym":g.name,"public_id":g.public_id}).raise_for_status()
def emit(t,**d):
    u=os.getenv("N8N_EVENT_URL")
    if u:
        payload={"type":t,**d,"event_id":uuid.uuid4().hex}
        threading.Thread(target=lambda:_safe(u,payload),daemon=True).start()
def _safe(u,p):
    try:_post(u,p)
    except Exception as e:print("n8n event",e)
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
        stale=(j.purpose=="EXP" and str(m.expiry)!=j.ref) or (j.purpose=="INACT" and str(m.last_visit or m.join_date)!=j.ref)
        consent=m.consent_wa if j.kind=="WA" else m.consent_call
        if m.opted_out or not consent or stale or (j.kind=="CALL" and not g.call_on):
            j.status="SKIPPED";j.error="renewed/visited/opted-out/no consent";db.commit();continue
        if not(g.q_start<=hour<g.q_end):continue
        if j.kind=="CALL":
            day_start=dt.datetime.combine(today(),dt.time.min)-IST
            day_end=day_start+dt.timedelta(days=1)
            calls_today=db.scalar(select(func.count()).select_from(Job).where(
                Job.gym_id==g.id,Job.kind=="CALL",
                Job.status.in_(("DISPATCHED","SENT")),
                Job.dispatched_at>=day_start,Job.dispatched_at<day_end,
            )) or 0
            if calls_today>=g.call_limit:continue
        use_n8n=bool(j.kind!="CALL" and os.getenv("N8N_WEBHOOK_URL") and not(j.kind=="WA" and extras.wa_cfg(g.id)))
        claim_provider="n8n-dispatching" if use_n8n else "exotel-dispatching" if j.kind=="CALL" else "direct-dispatching"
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
            if use_n8n:
                n8n_dispatch(j,m,g)
                db.execute(update(Job).where(Job.id==job_id,Job.status=="DISPATCHING").values(
                    provider="n8n",status="DISPATCHED",dispatched_at=now(),provider_status="accepted",
                ))
            elif j.kind=="CALL":
                result=send_call(m,j.id)
                if result.mock:
                    db.execute(update(Job).where(Job.id==job_id,Job.status=="DISPATCHING").values(
                        provider="mock",status="SENT",dispatched_at=now(),provider_status="mock",
                    ))
                else:
                    db.execute(update(Job).where(Job.id==job_id,Job.status=="DISPATCHING").values(
                        provider="exotel:"+result.sid,status="DISPATCHED",dispatched_at=now(),
                        provider_status=result.status,
                    ))
            else:
                provider=send_wa(m,g,j.text)
                db.execute(update(Job).where(Job.id==job_id,Job.status=="DISPATCHING").values(
                    provider=provider,status="SENT",dispatched_at=now(),provider_status="sent",
                ))
        except Exception as e:
            db.refresh(j)
            if j.status!="DISPATCHING":
                continue
            if j.kind=="CALL":
                j.error=str(e)[:200] if isinstance(e,ExotelDispatchError) else "Exotel dispatch failed"
                j.provider=""
                if isinstance(e,ExotelDispatchError) and e.outcome_unknown:
                    j.status="FAILED";j.provider_status="dispatch_outcome_unknown"
                    j.error="Exotel may have accepted the call; outcome unknown. Manual review required."
                    notify(db,g.id,f"Call job {j.id} has an unknown dispatch outcome and needs review.","ALERT")
                    db.commit()
                    continue
                j.provider_status="dispatch_failed"
            j.tries+=1;j.error=j.error if j.kind=="CALL" else str(e)[:200]
            j.status="FAILED" if j.tries>=3 else "RETRYING";j.run_at=now()+dt.timedelta(minutes=5*2**j.tries)
            if j.status=="FAILED":emit("JOB_FAILED",gym_id=g.id,member_id=m.id,gym=g.name,public_id=g.public_id,member=m.name,phone=mask(m.phone),detail=f"{j.kind} {j.purpose}: {j.error}");notify(db,g.id,f"{j.kind} {j.purpose} to {m.name} failed: {j.error}","ALERT")
        db.commit()
def worker():
    while True:
        try:
            with SL() as db:
                for g in db.scalars(select(Gym)):scan(db,g);run_jobs(db,g);extras.sync_due(db,g);extras.monthly_due(db,g)
        except Exception as e:print("worker",e)
        time.sleep(60)

app=FastAPI(title="GymPilot")
@app.on_event("startup")
def boot():
    if os.getenv("AUTO_CREATE","1")=="1":Base.metadata.create_all(engine)   # production: AUTO_CREATE=0 and use Alembic
    e,p=os.getenv("MASTER_EMAIL"),os.getenv("MASTER_PASSWORD")
    with SL() as db:
        if e and p and not db.scalar(select(User).where(User.email==e)):db.add(User(email=e,pw=hp(p),role="MASTER"));db.commit()
    if os.getenv("WORKER","1")=="1":threading.Thread(target=worker,daemon=True).start()
@app.get("/")
def home():return FileResponse(os.path.join(os.path.dirname(__file__),"static","index.html"))
for page_path in(
    "/overview","/members","/attendance","/qr","/support","/billing","/platform",
    "/platform/gyms","/platform/plans","/platform/staff","/platform/audit",
    "/import","/reports","/automations","/integrations","/team","/alerts",
    "/security","/profile",
):
    app.add_api_route(page_path,home,methods=["GET"],include_in_schema=False)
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
from gympilot_core.routes.core import router as core_router

app.include_router(core_router,prefix="/api")
app.include_router(extras.router,prefix="/api")
app.include_router(extras.pages)
