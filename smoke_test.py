"""End-to-end check against a RUNNING server: python smoke_test.py  (BASE=http://127.0.0.1:8000)"""
import os,random,requests,datetime as dt,io
B=os.getenv("BASE","http://127.0.0.1:8000")+"/api";R=random.randint(1000,9999);ok=0;bad=0
def chk(n,c):
    global ok,bad
    print(("PASS ","FAIL ")[not c]+n);ok+=bool(c);bad+=not c
def call(m,p,t=None,j=None):return requests.request(m,B+p,json=j,headers={"Authorization":"Bearer "+t} if t else {})
def reg(n):return call("POST","/register",j={"gym":n,"email":f"{n}{R}@t.com","password":"Passw0rd!"}).json()["token"]
A,G=reg("gymA"),reg("gymB")
call("PUT","/settings",A,{"wa_on":True,"call_on":True,"paused":False,"q_start":0,"q_end":24,"inactive_days":7})
old=(dt.date.today()-dt.timedelta(days=10)).isoformat();ph=f"98{R}{R}12"[:10]
r=call("POST","/members",A,{"name":"Rohit Sharma","phone":ph,"plan":"Monthly","amount":1500,"join_date":old,"consent_wa":True,"consent_call":True});chk("add member",r.ok);mid=r.json().get("id")
chk("gym B sees no members",call("GET","/members",G).json()==[])
chk("gym B cannot check-in gym A member",call("POST",f"/members/{mid}/checkin",G).status_code==404)
chk("gym B cannot read gym A member profile",call("GET",f"/members/{mid}",G).status_code==404)
today_text=dt.date.today().isoformat()
member_filtered=call("GET",f"/members?start_date={old}&end_date={today_text}&q={mid}&subscription=Monthly",A)
chk("members filter by date, member ID and subscription",member_filtered.ok and len(member_filtered.json())==1 and member_filtered.json()[0]["id"]==mid)
phone_filtered=call("GET",f"/members?q={ph}",A)
chk("members filter by contact number",phone_filtered.ok and any(m["id"]==mid for m in phone_filtered.json()))
dashboard_range=call("GET",f"/dashboard?start_date={old}&end_date={today_text}",A)
chk("owner dashboard date range",dashboard_range.ok and dashboard_range.json().get("period_members",0)>=1)
ticket=call("POST","/support",A,{"subject":"Check-in help","description":"The QR check-in is not recording attendance."})
tid=ticket.json().get("id")
chk("owner creates support ticket",ticket.ok and bool(tid))
chk("support tickets isolated by gym",len(call("GET","/support",A).json())==1 and call("GET","/support",G).json()==[])
chk("support filters by date",len(call("GET",f"/support?start_date={today_text}&end_date={today_text}",A).json())==1)
chk("owner can reply to own ticket",call("POST",f"/support/{tid}/messages",A,{"body":"I have tried scanning again."}).ok)
chk("other gym cannot read ticket thread",call("GET",f"/support/{tid}/messages",G).status_code==403)
call("POST","/agent/run",A);jobs=call("GET","/jobs",A).json();ps={(j["kind"],j["purpose"]) for j in jobs}
chk("welcome WA queued",("WA","WELCOME") in ps);chk("inactivity WA+call queued",("WA","INACT") in ps and ("CALL","INACT") in ps)
chk("jobs sent/dispatched",all(j["status"] in("SENT","DISPATCHED") for j in jobs))
chk("automation history filters by date",len(call("GET",f"/jobs?start_date={today_text}&end_date={today_text}",A).json())>=1)
url=call("GET","/qr/link",A).json()["url"];tok=url.rstrip("/").split("/")[-1]
o=requests.post(f"{B}/scan/{tok}/otp",json={"phone":ph}).json();chk("otp issued",bool(o.get("otp")))
v=requests.post(f"{B}/scan/{tok}/verify",json={"phone":ph,"otp":o.get("otp","")}).json();chk("otp verified",bool(v.get("session")))
chk("attendance approved",requests.post(f"{B}/scan/{tok}/approve",json={"session":v.get("session","")}).ok)
attendance_today=call("GET",f"/attendance?start_date={today_text}&end_date={today_text}",A)
chk("attendance section counts check-ins by date",attendance_today.ok and attendance_today.json().get("total_checkins")==1 and attendance_today.json().get("today_checkins")==1)
chk("member list includes join date",any(m["id"]==mid and m["join_date"]==old for m in call("GET","/members",A).json()))
attendance_export=call("GET",f"/attendance/export.xlsx?start_date={today_text}&end_date={today_text}",A)
chk("attendance export endpoint",attendance_export.status_code==200)
call("POST","/members",G,{"name":"Other","phone":"9000000001","plan":"Monthly"})
chk("cross-gym scan rejected",requests.post(f"{B}/scan/{tok}/otp",json={"phone":"9000000001"}).status_code==404)
j=requests.post(f"{B}/public/join/"+call("GET","/dashboard",A).json()["public_id"],json={"name":"Neha","phone":"9111111111","plan":"Monthly","cw":True}).ok
chk("self-registration",j);e=call("GET","/enquiries",A).json();chk("pending enquiry",len(e)==1)
chk("owner approves",call("POST",f"/enquiries/{e[0]['id']}/approve",A,{"amount":1500}).ok)
chk("csv preview",call("POST","/import",A,{"csv":"name,phone,plan\nAmit,9222222222,Monthly\nBad,12,Monthly"}).json()["valid"]==1)
from openpyxl import Workbook,load_workbook
attendance_book=load_workbook(io.BytesIO(attendance_export.content),read_only=True,data_only=True) if attendance_export.ok else None
attendance_rows=list(attendance_book["Attendance"].iter_rows(min_row=2,values_only=True)) if attendance_book else []
chk("attendance export contains filtered member rows",bool(attendance_book and "Summary" in attendance_book.sheetnames and any(row[1]==mid and row[3]=="Rohit Sharma" for row in attendance_rows)))
if attendance_book:attendance_book.close()
upi_member=call("POST","/members",A,{"name":"UPI Receipt Test","phone":f"94{R:04d}3210","plan":"Monthly","amount":900,"method":"upi","upi_app":"google_pay","upi_id":"gymuser@okaxis","transaction_id":f"UPI-{R}-RECEIPT"})
upi_member_id=upi_member.json().get("id")
upi_history=call("GET",f"/members/{upi_member_id}",A).json() if upi_member.ok else {}
chk("UPI receipt records app, payer ID and transaction reference",upi_member.ok and upi_history["payments"][0]["method"]=="upi" and upi_history["payments"][0]["upi_app"]=="google_pay" and upi_history["payments"][0]["upi_id"]=="gymuser@okaxis" and upi_history["payments"][0]["transaction_id"]==f"UPI-{R}-RECEIPT")
duplicate_upi=call("POST","/members",A,{"name":"Duplicate receipt","phone":f"95{R:04d}3210","plan":"Monthly","amount":900,"method":"upi","upi_app":"google_pay","upi_id":"gymuser@okaxis","transaction_id":f" UPI-{R}-RECEIPT "})
chk("duplicate UPI transaction is rejected",duplicate_upi.status_code==409)
invalid_upi=call("POST","/members",A,{"name":"Missing receipt","phone":f"96{R:04d}3210","plan":"Monthly","amount":900,"method":"upi","upi_id":"gymuser@okaxis"})
chk("UPI payment requires transaction reference",invalid_upi.status_code==422)
upi_renewal=call("POST",f"/members/{mid}/pay",A,{"plan":"Monthly","amount":1200,"method":"upi","upi_app":"phonepe","upi_id":"owner@okaxis","transaction_id":f"UPI-{R}-RENEWAL"})
renewal_history=call("GET",f"/members/{mid}",A).json() if upi_renewal.ok else {}
chk("renewal saves UPI receipt details",upi_renewal.ok and any(p["transaction_id"]==f"UPI-{R}-RENEWAL" and p["upi_app"]=="phonepe" for p in renewal_history.get("payments",[])))
event_headers={"X-GymPilot-Secret":"invalid"}
unauthorized_event=requests.post(B+"/n8n/event",headers=event_headers,json={"event_id":f"unauthorized-{R:04d}-event","public_id":"unknown","type":"TEST","member_id":mid})
chk("n8n event endpoint rejects invalid shared secret",unauthorized_event.status_code==401)
try:
    from dotenv import dotenv_values
    test_env=dotenv_values(".env")
except Exception:
    test_env={}
n8n_secret=os.getenv("N8N_SECRET") or test_env.get("N8N_SECRET") or ""
event_public_id=dashboard_range.json().get("public_id","")
if n8n_secret:
    event_payload={"event_id":f"smoke-event-{R:04d}-gym-a","public_id":event_public_id,"type":"SMOKE_TEST","member_id":mid,"member":"Rohit Sharma","phone":"98******12","detail":"event export test"}
    event_response=requests.post(B+"/n8n/event",headers={"X-GymPilot-Secret":n8n_secret},json=event_payload)
    chk("n8n event is stored for the owning gym",event_response.ok)
    duplicate_event=requests.post(B+"/n8n/event",headers={"X-GymPilot-Secret":n8n_secret},json=event_payload)
    chk("n8n event IDs are idempotent",duplicate_event.ok and duplicate_event.json().get("duplicate") is True)
    other_gym_id=call("GET","/dashboard",G).json().get("public_id","")
    cross_tenant_event=dict(event_payload,event_id=f"smoke-event-{R:04d}-cross-gym",public_id=other_gym_id)
    chk("n8n cannot attach another gym's member to an event",requests.post(B+"/n8n/event",headers={"X-GymPilot-Secret":n8n_secret},json=cross_tenant_event).status_code==404)
else:
    print("SKIP n8n event persistence checks: set N8N_SECRET in .env and the server environment")
def report_sheets(params,token=A):
    response=requests.get(B+"/reports/export.xlsx",headers={"Authorization":"Bearer "+token},params=params)
    if not response.ok:return response.status_code,{}
    book=load_workbook(io.BytesIO(response.content),read_only=True,data_only=True)
    sheets={name:list(book[name].iter_rows(min_row=2,values_only=True)) for name in("Members","Payments","Attendance","Automations","Events")}
    book.close()
    return response.status_code,sheets
report_params={"start_date":old,"end_date":today_text,"q":"Rohit Sharma","subscription":"Monthly"}
report_status,report_rows=report_sheets(report_params)
chk("reports filter by date, member name and subscription",report_status==200 and any(row[2]=="Rohit Sharma" for row in report_rows.get("Members",[])))
chk("combined report contains automation and event sheets",report_status==200 and "Automations" in report_rows and "Events" in report_rows)
report_params["q"]=str(mid)
report_status,report_rows=report_sheets(report_params)
chk("reports filter by member ID",report_status==200 and any(row[2]=="Rohit Sharma" for row in report_rows.get("Members",[])))
report_params["q"]=ph
report_status,report_rows=report_sheets(report_params)
contact_filter_ok=all(any(row[2]=="Rohit Sharma" for row in report_rows.get(sheet,[])) for sheet in("Members","Payments","Attendance"))
contact_filter_ok=contact_filter_ok and any(row[3]=="Rohit Sharma" for row in report_rows.get("Automations",[]))
if n8n_secret:contact_filter_ok=contact_filter_ok and any(row[4]=="Rohit Sharma" for row in report_rows.get("Events",[]))
chk("reports filter by contact number across sheets",report_status==200 and contact_filter_ok)
report_params.update({"start_date":today_text,"end_date":today_text,"q":"UPI Receipt Test"})
report_status,report_rows=report_sheets(report_params)
chk("report export includes UPI receipt details",report_status==200 and any(row[2]=="UPI Receipt Test" and row[6]=="upi" and row[7]=="google_pay" and row[8]=="gymuser@okaxis" and row[9]==f"UPI-{R}-RECEIPT" for row in report_rows.get("Payments",[])))
report_params.update({"start_date":today_text,"end_date":today_text,"q":"Rohit Sharma"})
report_status,report_rows=report_sheets(report_params)
recent_events_ok=not n8n_secret or any(row[4]=="Rohit Sharma" for row in report_rows.get("Events",[]))
chk("reports date range applies each sheet's event date",report_status==200 and not any(row[2]=="Rohit Sharma" for row in report_rows.get("Members",[])) and any(row[2]=="Rohit Sharma" for row in report_rows.get("Payments",[])) and any(row[2]=="Rohit Sharma" for row in report_rows.get("Attendance",[])) and any(row[3]=="Rohit Sharma" for row in report_rows.get("Automations",[])) and recent_events_ok)
other_status,other_rows=report_sheets({"start_date":old,"end_date":today_text,"q":"Rohit Sharma"},G)
chk("owner report excludes another gym's automations and events",other_status==200 and not other_rows.get("Automations") and not other_rows.get("Events"))
report_params["start_date"]=old;report_params["end_date"]=today_text
import_phone=f"91{R:04d}3210"
csv_bytes=f"name,phone,plan,amount\nImported CSV,{import_phone},Monthly,400\n".encode()
csv_preview=requests.post(B+"/import/upload",headers={"Authorization":"Bearer "+A},data={"confirm":"false"},files={"file":("members.csv",csv_bytes,"text/csv")})
chk("CSV upload preview",csv_preview.ok and csv_preview.json().get("valid")==1)
csv_confirm=requests.post(B+"/import/upload",headers={"Authorization":"Bearer "+A},data={"confirm":"true"},files={"file":("members.csv",csv_bytes,"text/csv")})
chk("CSV upload confirmation",csv_confirm.ok and csv_confirm.json().get("imported")==1)
chk("CSV import appears in members",any(m["name"]=="Imported CSV" for m in call("GET","/members",A).json()))
wb=Workbook();ws=wb.active;ws.append(["name","phone","plan","amount"]);ws.append(["Imported Excel",f"92{R:04d}3210","Monthly",500]);xlsx=io.BytesIO();wb.save(xlsx)
xlsx_preview=requests.post(B+"/import/upload",headers={"Authorization":"Bearer "+A},data={"confirm":"false"},files={"file":("members.xlsx",xlsx.getvalue(),"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
chk("Excel upload preview",xlsx_preview.ok and xlsx_preview.json().get("valid")==1)
xlsx_confirm=requests.post(B+"/import/upload",headers={"Authorization":"Bearer "+A},data={"confirm":"true"},files={"file":("members.xlsx",xlsx.getvalue(),"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
chk("Excel upload confirmation",xlsx_confirm.ok and xlsx_confirm.json().get("imported")==1)
chk("Excel import appears in members",any(m["name"]=="Imported Excel" for m in call("GET","/members",A).json()))
unsupported=requests.post(B+"/import/upload",headers={"Authorization":"Bearer "+A},data={"confirm":"false"},files={"file":("members.xls",b"x","application/vnd.ms-excel")})
chk("legacy Excel upload rejected",unsupported.status_code==415)
chk("excel report",call("GET","/reports/members/xlsx",A).status_code==200);chk("subscription trial",call("GET","/subscription",A).json()["status"]=="ACTIVE")
pid=call("GET","/dashboard",A).json()["public_id"]
chk("create staff",call("POST","/staff",A,{"email":f"s{R}@t.com","password":"Passw0rd!","perms":["view","attendance"]}).ok)
S=call("POST","/login",j={"email":f"s{R}@t.com","password":"Passw0rd!"}).json()["token"]
chk("staff can list members",call("GET","/members",S).ok)
chk("staff view permission opens member profile",call("GET",f"/members/{mid}",S).ok)
chk("staff blocked from reports/settings/add",call("GET","/reports/members/xlsx",S).status_code==403 and call("PUT","/settings",S,{}).status_code in(403,422) and call("POST","/members",S,{"name":"x","phone":"9333333333","plan":"Monthly"}).status_code==403)
chk("branch create + list",call("POST","/branches",A,{"name":"Main","address":"x"}).ok and len(call("GET","/branches",A).json())==1)
chk("gym B sees no branches",call("GET","/branches",G).json()==[])
chk("alerts endpoint",call("GET","/notifications",A).ok)
chk("alerts filter by date",call("GET",f"/notifications?start_date={today_text}&end_date={today_text}",A).ok)
chk("billing history filter by date",call("GET",f"/subscription?start_date={old}&end_date={today_text}",A).ok)
member_otp=requests.post(f"{B}/me/otp",json={"public_id":pid,"phone":ph})
chk("member portal OTP",member_otp.ok)
if member_otp.ok and member_otp.json().get("otp"):
    member_session=requests.post(f"{B}/me/verify",json={"public_id":pid,"phone":ph,"otp":member_otp.json()["otp"]}).json().get("session","")
    mh={"X-Session":member_session}
    member_ticket=requests.post(f"{B}/me/tickets",headers=mh,json={"subject":"Membership help","description":"Please check my membership record."})
    member_tid=member_ticket.json().get("id")
    chk("member creates private support ticket",member_ticket.ok and bool(member_tid))
    owner_tickets=call("GET","/member-support",A).json()
    chk("gym owner sees member support ticket",any(t["id"]==member_tid for t in owner_tickets))
    chk("member support filters by date",any(t["id"]==member_tid for t in call("GET",f"/member-support?start_date={today_text}&end_date={today_text}",A).json()))
    changed_ticket=call("PATCH",f"/member-support/{member_tid}",A,{"status":"RESOLVED"})
    chk("gym owner can resolve member ticket",changed_ticket.ok and changed_ticket.json().get("status")=="RESOLVED")
    chk("other gym cannot view member ticket",call("GET",f"/member-support/{member_tid}/messages",G).status_code==404)
    chk("member sees own tickets",requests.get(B+"/me/tickets",headers=mh).json()[0]["id"]==member_tid)
else:
    chk("member creates private support ticket",False)
    chk("gym owner sees member support ticket",False)
    chk("member support filters by date",False)
    chk("gym owner can resolve member ticket",False)
    chk("other gym cannot view member ticket",False)
    chk("member sees own tickets",False)
def totp(sec):
    import base64,struct,hmac,time
    k=base64.b32decode(sec+"="*(-len(sec)%8));x=hmac.new(k,struct.pack(">Q",int(time.time()//30)),"sha1").digest();o=x[-1]&15
    return f"{(struct.unpack('>I',x[o:o+4])[0]&0x7fffffff)%10**6:06d}"
sec=call("POST","/mfa/setup",G).json()["secret"];chk("MFA enable",call("POST","/mfa/enable",G,{"code":totp(sec)}).ok)
chk("login needs MFA code",requests.post(B+"/login",json={"email":f"gymB{R}@t.com","password":"Passw0rd!"}).status_code==401)
chk("login with MFA code",requests.post(B+"/login",json={"email":f"gymB{R}@t.com","password":"Passw0rd!","code":totp(sec)}).ok)
chk("security status",call("GET","/security",A).json()["email_verified"] in(True,False))
a=call("POST","/assistant",A,{"question":"who has not visited in 7 days"});chk("assistant answers",a.ok and bool(a.json()["answer"]))
chk("monthly report endpoint",call("POST","/monthly-reports/generate",A,{}).ok);chk("monthly list",call("GET","/monthly-reports",A).ok)
chk("whatsapp config status",call("GET","/whatsapp",A).json()["using"]=="platform number")
profile=call("GET","/profile",A).json()
chk("gym profile read",profile["public_id"]==pid and profile["owner_email"]==f"gymA{R}@t.com")
updated=call("PUT","/profile",A,{"name":"Gym A Fitness","owner_name":"Rohit Owner","address":"10 Main Road","city":"Pune"})
chk("gym profile edit",updated.ok and call("GET","/profile",A).json()["name"]=="Gym A Fitness")
chk("dashboard exposes gym owner name",call("GET","/dashboard",A).json().get("owner_name")=="Rohit Owner")
chk("owner cannot read platform audit",call("GET","/admin/audit",A).status_code==403)
dashboard=call("GET","/dashboard",A).json();qr_link=call("GET","/qr/link",A).json()["url"]
chk("dashboard exposes canonical public URL",dashboard["public_url"].startswith(("http://","https://")))
chk("QR link uses canonical public URL",qr_link.startswith(dashboard["public_url"]+"/scan/"))
try:
    from dotenv import dotenv_values
    env_values=dotenv_values(".env")
except Exception:
    env_values={}
master_email=os.getenv("MASTER_EMAIL") or env_values.get("MASTER_EMAIL")
master_password=os.getenv("MASTER_PASSWORD") or env_values.get("MASTER_PASSWORD")
if master_email and master_password:
    master_login=call("POST","/login",j={"email":master_email,"password":master_password})
    if master_login.ok:
        M=master_login.json()["token"]
        platform_staff=call("POST","/admin/staff",M,{"email":f"support-{R}@t.com","password":"PlatformSupport123!","role":"Support"})
        chk("master creates role-scoped platform staff",platform_staff.ok and "support" in platform_staff.json().get("permissions",[]))
        platform_staff_login=call("POST","/login",j={"email":f"support-{R}@t.com","password":"PlatformSupport123!"})
        staff_token=platform_staff_login.json().get("token","")
        chk("platform staff sees only assigned support area",platform_staff_login.ok and platform_staff_login.json().get("role")=="MASTER_STAFF" and call("GET","/admin/support",staff_token).ok and call("GET","/admin/analytics",staff_token).status_code==403)
        chk("platform staff management is owner-only",call("GET","/admin/staff",staff_token).status_code==403)
        filtered_audit=call("GET",f"/admin/audit?start_date={today_text}&end_date={today_text}&action=PLATFORM_STAFF_CREATED",M)
        chk("audit log filters by date and exact action",filtered_audit.ok and any(row["action"]=="PLATFORM_STAFF_CREATED" for row in filtered_audit.json()["logs"]))
        formula_name='=HYPERLINK("https://example.test","open")'
        formula_member=call("POST","/members",A,{"name":formula_name,"phone":f"93{R:04d}3210","plan":"Monthly","amount":0})
        chk("formula-like member can be recorded",formula_member.ok)
        today_text=dt.date.today().isoformat()
        analytics=call("GET",f"/admin/analytics?start_date={today_text}&end_date={today_text}",M)
        chk("master date-filter analytics",analytics.ok and analytics.json().get("start_date")==today_text)
        invalid_range=call("GET",f"/admin/analytics?start_date={today_text}&end_date=2020-01-01",M)
        chk("master rejects reversed date range",invalid_range.status_code==400)
        export=call("GET",f"/admin/export.xlsx?start_date={today_text}&end_date={today_text}",M)
        if export.ok:
            from openpyxl import load_workbook
            export_book=load_workbook(io.BytesIO(export.content),read_only=True,data_only=True)
            chk("master Excel export sheets",{"Summary","Gyms","Members","Payments","Attendance","Automations","Events","Member tickets"}.issubset(set(export_book.sheetnames)))
            member_rows=list(export_book["Members"].iter_rows(values_only=False))
            safe_formula=any(cell.value=="'"+formula_name and cell.data_type=="s" for row in member_rows for cell in row)
            chk("Excel export neutralizes formula-like values",safe_formula)
            summary_values={row[0].value:row[1].value for row in export_book["Summary"].iter_rows(min_row=4,values_only=False)}
            chk("Excel export includes summary counts",summary_values.get("Gym accounts",0)>=2 and summary_values.get("Members in range",0)>=1)
            export_book.close()
        else:
            chk("master Excel export sheets",False)
            chk("Excel export neutralizes formula-like values",False)
            chk("Excel export includes summary counts",False)
        gym_rows=call("GET","/admin/gyms",M)
        gym=next((x for x in gym_rows.json() if x["public_id"]==pid),None) if gym_rows.ok else None
        detail=call("GET",f"/admin/gyms/{gym['id']}",M) if gym else None
        chk("master gym detail view",bool(detail and detail.ok and detail.json()["profile"]["city"]=="Pune"))
        removed_staff=call("DELETE",f"/admin/staff/{platform_staff.json()['id']}",M) if platform_staff.ok else None
        chk("master removes platform staff",bool(removed_staff and removed_staff.ok))
    else:
        print("SKIP master analytics/export: master login unavailable (credentials or MFA required)")
else:
    print("SKIP master analytics/export: set MASTER_EMAIL and MASTER_PASSWORD in the server environment or .env")
print(f"\n{ok} passed, {bad} failed")
if bad:raise SystemExit(1)
