"""v8 business rules: no free trial, unlimited members, platform freeze on expiry, renewal banners data,
and the project owner's full read/backup access to every gym. Runs offline against a temporary SQLite database."""
import datetime as dt
import io
import json
import os
import tempfile
import unittest
import uuid
from unittest.mock import patch

_db = os.path.join(tempfile.mkdtemp(), "plans.db")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_db}")
os.environ.update({"APP_SECRET": "test-secret", "AUTO_CREATE": "1", "WORKER": "0"})
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import app as gp  # noqa: E402
import extras  # noqa: E402
from gympilot_core.database import SL  # noqa: E402
from gympilot_core.models import AuditLog, Gym, GymSub, Notif, SubPlan, User  # noqa: E402

PW = "Owner@1234"


class PlanEnforcementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = TestClient(gp.app)
        cls.http = cls.ctx.__enter__()
        cls.tag = uuid.uuid4().hex[:8]
        with SL() as db:   # a platform owner that does not depend on which test module configured the environment
            db.add(User(email=f"master-{cls.tag}@x.test", pw=gp.hp("Master@12345"), role="MASTER"))
            db.commit()
        cls.master = cls.login(f"master-{cls.tag}@x.test", "Master@12345")
        plans = cls.http.get("/api/admin/plans", headers=cls.master).json()
        cls.plan_id = next(p["id"] for p in plans if p["billing_cycle"] == "monthly")
        cls.yearly_plan_id = next(p["id"] for p in plans if p["billing_cycle"] == "yearly")

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    @classmethod
    def login(cls, email, password):
        r = cls.http.post("/api/login", json={"email": email, "password": password})
        assert r.status_code == 200, r.text
        return {"Authorization": "Bearer " + r.json()["token"]}

    def new_gym(self, subscribed=True, name=None):
        tag = uuid.uuid4().hex[:8]
        name = name or f"Gym {tag}"
        r = self.http.post("/api/register", json={"gym": name, "email": f"o-{tag}@g.test", "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        owner = {"Authorization": "Bearer " + r.json()["token"]}
        gym_id = next(g["id"] for g in self.http.get("/api/admin/gyms", headers=self.master).json() if g["name"] == name)
        if subscribed:
            self.grant(gym_id)
        return gym_id, owner, f"o-{tag}@g.test"

    def grant(self, gym_id, months=1):
        r = self.http.post(f"/api/admin/gyms/{gym_id}/subscribe", headers=self.master, json={"plan_id": self.plan_id, "months": months})
        self.assertEqual(r.status_code, 200, r.text)

    def set_ends(self, gym_id, days_from_today):
        with SL() as db:
            sub = db.scalar(select(GymSub).where(GymSub.gym_id == gym_id))
            sub.ends = gp.today() + dt.timedelta(days=days_from_today)
            db.commit()

    def add_member(self, owner, i, phone=None):
        return self.http.post("/api/members", headers=owner, json={"name": f"Member {i}", "phone": phone or f"98{i:08d}", "plan": "Monthly", "amount": 500})

    # ------------------------------------------------------------ no free trial
    def test_new_gym_has_no_trial_and_is_frozen_until_it_buys_a_plan(self):
        gym_id, owner, _ = self.new_gym(subscribed=False)
        sub = self.http.get("/api/subscription", headers=owner).json()
        self.assertEqual((sub["status"], sub["plan"], sub["locked"], sub["ends"], sub["days_left"]), ("NO_PLAN", "No plan", True, "", None))
        for path in ("/api/members", "/api/dashboard", "/api/attendance"):
            r = self.http.get(path, headers=owner)
            self.assertEqual((r.status_code, r.json()["detail"]), (402, "PLAN_EXPIRED"), path)
        self.assertEqual(self.add_member(owner, 1).status_code, 402)
        with SL() as db:   # nothing was written for the gym: no trial row exists
            self.assertIsNone(db.scalar(select(GymSub).where(GymSub.gym_id == gym_id)))
        ws = self.http.get("/api/workspace", headers=owner).json()   # the frozen screen can still load its identity and plan state
        self.assertTrue(ws["plan"]["locked"])
        self.assertEqual(ws["plan"]["status"], "NO_PLAN")
        row = next(g for g in self.http.get("/api/admin/gyms", headers=self.master).json() if g["id"] == gym_id)
        self.assertEqual((row["plan"], row["plan_status"]), ("No plan", "NO_PLAN"))

    def test_paying_unlocks_and_a_legacy_trial_row_never_does(self):
        gym_id, owner, _ = self.new_gym(subscribed=False)
        with SL() as db:   # an old free-trial row (no plan) that is still in the future must not unlock anything
            db.add(GymSub(gym_id=gym_id, plan_id=None, ends=gp.today() + dt.timedelta(days=5)))
            db.commit()
        self.assertEqual(self.http.get("/api/members", headers=owner).status_code, 402)
        self.grant(gym_id, months=1)   # activation starts from today, not from the leftover trial end date
        sub = self.http.get("/api/subscription", headers=owner).json()
        self.assertEqual(sub["status"], "ACTIVE")
        self.assertEqual(sub["ends"], str(gp.add_months(gp.today(), 1)))
        self.assertEqual(self.http.get("/api/members", headers=owner).status_code, 200)

    def test_purge_removes_trial_rows_and_limits_but_keeps_paid_plans(self):
        paid_id, _, _ = self.new_gym(subscribed=True)
        trial_id, _, _ = self.new_gym(subscribed=False)
        with SL() as db:
            db.add(GymSub(gym_id=trial_id, plan_id=None, ends=gp.today() + dt.timedelta(days=2)))
            db.add(SubPlan(name=f"Old {self.tag}", price=1, member_limit=50))
            db.commit()
            trials, limited = extras.purge_free_trials(db)
            self.assertGreaterEqual(trials, 1)
            self.assertGreaterEqual(limited, 1)
            self.assertIsNone(db.scalar(select(GymSub).where(GymSub.gym_id == trial_id)))
            self.assertIsNotNone(db.scalar(select(GymSub).where(GymSub.gym_id == paid_id)))
            self.assertEqual(db.scalar(select(SubPlan.id).where(SubPlan.member_limit != 0)), None)
            self.assertEqual(extras.purge_free_trials(db), (0, 0))   # idempotent

    # ------------------------------------------------------------ v9: two plans only (monthly, yearly)
    def public_id(self, owner):
        return self.http.get("/api/subscription", headers=owner).json()["public_id"]   # works while the gym is frozen

    def test_exactly_one_monthly_and_one_yearly_plan_and_no_second_cycle_question(self):
        plans = self.http.get("/api/admin/plans", headers=self.master).json()
        self.assertTrue({"monthly", "yearly"} <= {p["billing_cycle"] for p in plans})
        self.assertTrue(all(p["billing_cycle"] in ("monthly", "yearly") and p["months"] == (1 if p["billing_cycle"] == "monthly" else 12) for p in plans))
        _, owner, _ = self.new_gym(subscribed=False)
        seen = self.http.get("/api/subscription", headers=owner).json()["plans"]
        cycles = [p["billing_cycle"] for p in seen]
        self.assertEqual(cycles, sorted(cycles))   # monthly cards come before yearly cards
        # a second plan for a cycle that is taken is refused with a plain message
        r = self.http.post("/api/admin/plans", headers=self.master, json={"name": "Extra", "billing_cycle": "yearly", "price": 5000})
        self.assertEqual(r.status_code, 409)
        self.assertIn("yearly plan already exists", r.json()["detail"])

    def test_validation_errors_are_text_never_a_list_of_objects(self):
        for body, word in (({"name": "Turbo 365", "billing_cycle": "yearly"}, "Price"),
                           ({"name": "Turbo 365", "billing_cycle": "yearly", "price": 0}, "Price"),
                           ({"name": "", "billing_cycle": "yearly", "price": 10}, "Name"),
                           ({"name": "X", "billing_cycle": "weekly", "price": 10}, "Billing cycle")):
            r = self.http.post("/api/admin/plans", headers=self.master, json=body)
            self.assertEqual(r.status_code, 422, body)
            self.assertIsInstance(r.json()["detail"], str)   # the browser used to show "[object Object]" for a list
            self.assertIn(word, r.json()["detail"])
            self.assertTrue(r.json()["errors"])

    def test_activate_by_public_gym_id_not_database_id(self):
        gym_id, owner, _ = self.new_gym(subscribed=False)
        pid = self.public_id(owner)
        self.assertRegex(pid, r"^GYM-\d+$")
        # the database row number is not a Gym ID
        r = self.http.post("/api/admin/subscribe", headers=self.master, json={"gym_id": str(gym_id), "plan_id": self.plan_id})
        self.assertEqual(r.status_code, 404, r.text)
        self.assertIn("GYM-10003", r.json()["detail"])
        # unknown gym ID
        self.assertEqual(self.http.post("/api/admin/subscribe", headers=self.master, json={"gym_id": "GYM-99999999", "plan_id": self.plan_id}).status_code, 404)
        # GYM-xxxxx works in any case or spacing, and a yearly plan defaults to 12 months
        r = self.http.post("/api/admin/subscribe", headers=self.master, json={"gym_id": f"  {pid.lower().replace('-', ' ')} ", "plan_id": self.yearly_plan_id})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["public_id"], d["months"], d["billing_cycle"]), (pid, 12, "yearly"))
        self.assertEqual(d["ends"], str(gp.add_months(gp.today(), 12)))
        self.assertEqual(self.http.get("/api/members", headers=owner).status_code, 200)   # unfrozen
        # an explicit month count overrides the plan period (complimentary grant)
        _, owner2, _ = self.new_gym(subscribed=False)
        digits = self.public_id(owner2).split("-")[1]
        r = self.http.post("/api/admin/subscribe", headers=self.master, json={"gym_id": digits, "plan_id": self.plan_id, "months": 3})
        self.assertEqual((r.status_code, r.json()["months"]), (200, 3), r.text)
        with SL() as db:
            self.assertTrue(db.scalar(select(AuditLog.id).where(AuditLog.action == "SUBSCRIPTION_ACTIVATED", AuditLog.after_json.contains(self.public_id(owner2)))))

    def test_activation_by_gym_id_follows_platform_role_permissions(self):
        _, owner, _ = self.new_gym(subscribed=False)
        pid = self.public_id(owner)
        for role, allowed in (("Billing", True), ("Support", False)):
            email = f"{role.lower()}-{uuid.uuid4().hex[:6]}@x.test"
            r = self.http.post("/api/admin/staff", headers=self.master, json={"email": email, "password": "Platform@12345", "role": role})
            self.assertEqual(r.status_code, 200, r.text)
            staff = self.login(email, "Platform@12345")
            r = self.http.post("/api/admin/subscribe", headers=staff, json={"gym_id": pid, "plan_id": self.plan_id})
            self.assertEqual(r.status_code == 200, allowed, (role, r.text))
        self.assertIn(self.http.post("/api/admin/subscribe", headers=owner, json={"gym_id": pid, "plan_id": self.plan_id}).status_code, (401, 403))

    def test_owner_can_request_a_plan_while_frozen_and_it_reaches_the_platform_team(self):
        gym_id, owner, _ = self.new_gym(subscribed=False)
        self.assertEqual(self.http.get("/api/members", headers=owner).status_code, 402)   # frozen
        r = self.http.post("/api/subscription/request", headers=owner, json={"plan_id": self.yearly_plan_id})
        self.assertEqual((r.status_code, r.json()["already_requested"]), (200, False), r.text)
        again = self.http.post("/api/subscription/request", headers=owner, json={"plan_id": self.yearly_plan_id}).json()
        self.assertEqual((again["already_requested"], again["ticket_id"]), (True, r.json()["ticket_id"]))   # no duplicate tickets
        tickets = [t for t in self.http.get("/api/admin/support", headers=self.master).json() if t["id"] == r.json()["ticket_id"]]
        self.assertEqual(len(tickets), 1)
        self.assertIn("Plan request", tickets[0]["subject"])
        self.assertIn(self.public_id(owner), tickets[0]["description"])
        self.assertEqual((tickets[0]["priority"], tickets[0]["status"]), ("HIGH", "OPEN"))
        self.assertEqual(self.http.post("/api/subscription/request", headers=owner, json={"plan_id": 999999}).status_code, 404)

    # ------------------------------------------------------------ unlimited members
    def test_plans_have_no_member_limit(self):
        plans = self.http.get("/api/admin/plans", headers=self.master).json()
        self.assertTrue(plans and all(p["unlimited_members"] and "member_limit" not in p for p in plans))
        gym_id, owner, _ = self.new_gym()
        for i in range(60):   # the old default limit was 50
            self.assertEqual(self.add_member(owner, i).status_code, 200, i)
        sub = self.http.get("/api/subscription", headers=owner).json()
        self.assertEqual((sub["used"], sub["unlimited_members"]), (60, True))
        self.assertNotIn("limit", sub)

    # ------------------------------------------------------------ platform freeze on expiry
    def test_expired_plan_freezes_owner_staff_and_members_but_keeps_the_data(self):
        gym_id, owner, _ = self.new_gym()
        self.assertEqual(self.add_member(owner, 7, "9811111111").status_code, 200)
        staff_email = f"s-{uuid.uuid4().hex[:6]}@g.test"
        self.assertEqual(self.http.post("/api/staff", headers=owner, json={"email": staff_email, "password": "Staff@1234", "perms": ["view", "add"]}).status_code, 200)
        staff = self.login(staff_email, "Staff@1234")
        qr = self.http.get("/api/qr/link", headers=owner).json()["url"].rsplit("/", 1)[1]
        public_id = self.http.get("/api/profile", headers=owner).json()["public_id"]
        self.assertEqual(self.http.post(f"/api/scan/{qr}/otp", json={"phone": "9811111111"}).status_code, 200)   # works while active

        self.set_ends(gym_id, -1)   # ended yesterday
        sub = self.http.get("/api/subscription", headers=owner).json()
        self.assertEqual((sub["status"], sub["locked"], sub["days_left"]), ("EXPIRED", True, -1))
        for headers, paths in ((owner, ("/api/members", "/api/dashboard", "/api/attendance")), (staff, ("/api/members", "/api/dashboard"))):
            for path in paths:
                r = self.http.get(path, headers=headers)
                self.assertEqual((r.status_code, r.json()["detail"]), (402, "PLAN_EXPIRED"), (path, headers))
        self.assertEqual(self.http.post("/api/qr/rotate", headers=owner).status_code, 402)
        self.assertEqual(self.add_member(owner, 8).status_code, 402)
        self.assertEqual(self.http.post("/api/subscription/checkout", headers=owner, json={"plan_id": self.plan_id, "billing_cycle": "monthly"}).status_code, 503)   # billing stays reachable (Razorpay unset in tests)
        self.assertEqual(self.http.get("/api/workspace", headers=staff).json()["plan"]["status"], "EXPIRED")
        # members are frozen with their gym
        for path, body in ((f"/api/scan/{qr}/otp", {"phone": "9811111111"}), ("/api/me/otp", {"public_id": public_id, "phone": "9811111111"})):
            r = self.http.post(path, json=body)
            self.assertEqual((r.status_code, r.json()["detail"]), (403, extras.FROZEN_MESSAGE), path)
        with SL() as db:
            self.assertTrue(extras.gym_frozen(db, gym_id))
        # the project owner still sees everything, and renewing unlocks the gym with the data intact
        self.assertEqual(self.http.get(f"/api/admin/gyms/{gym_id}/members", headers=self.master).json()["total"], 1)
        self.grant(gym_id)
        self.assertEqual(self.http.get("/api/members", headers=owner).status_code, 200)
        self.assertEqual(len(self.http.get("/api/members", headers=owner).json()), 1)
        self.assertEqual(self.http.post(f"/api/scan/{qr}/otp", json={"phone": "9811111111"}).status_code, 200)

    def test_last_day_is_still_active(self):
        gym_id, owner, _ = self.new_gym()
        self.set_ends(gym_id, 0)
        self.assertEqual(self.http.get("/api/members", headers=owner).status_code, 200)
        self.assertEqual(self.http.get("/api/subscription", headers=owner).json()["days_left"], 0)

    # ------------------------------------------------------------ renewal banners + reminders
    def test_banner_data_for_six_to_zero_days(self):
        gym_id, owner, _ = self.new_gym()
        staff_email = f"s-{uuid.uuid4().hex[:6]}@g.test"
        self.http.post("/api/staff", headers=owner, json={"email": staff_email, "password": "Staff@1234", "perms": ["view"]})
        staff = self.login(staff_email, "Staff@1234")
        for days in (30, 7, 6, 5, 4, 3, 2, 1, 0):
            self.set_ends(gym_id, days)
            sub = self.http.get("/api/subscription", headers=owner).json()
            plan = self.http.get("/api/workspace", headers=staff).json()["plan"]   # staff see it on every section too
            for info in (sub, plan):
                self.assertEqual((info["days_left"], info["banner_days"], info["status"]), (days, 6, "ACTIVE"))

    def test_reminders_every_day_from_six_days_out_and_once_after_expiry(self):
        gym_id, _, email = self.new_gym()
        sent = []
        with patch.object(extras, "mail", lambda to, subject, body, **kw: sent.append((to, subject, body)) or True):
            for days in (8, 7, 6, 5, 4, 3, 2, 1, 0, -1):
                self.set_ends(gym_id, days)
                with SL() as db:
                    gym = db.get(Gym, gym_id)
                    extras.subscription_reminders(db, gym)
                    extras.subscription_reminders(db, gym)   # a second run on the same day adds nothing
            with SL() as db:
                texts = list(db.scalars(select(Notif.text).where(Notif.gym_id == gym_id, Notif.kind == "ALERT")))
        self.assertEqual(len(texts), 8)   # 6,5,4,3,2,1,0 days left + expired
        self.assertFalse(any("in 7 days" in t or "in 8 days" in t for t in texts))
        self.assertTrue(any("ends today" in t for t in texts) and any("frozen" in t for t in texts))
        self.assertEqual(len(sent), 8)
        self.assertTrue(all(to == email for to, _, _ in sent))

    def test_no_reminders_for_a_gym_that_never_bought_a_plan(self):
        gym_id, _, _ = self.new_gym(subscribed=False)
        with SL() as db:
            extras.subscription_reminders(db, db.get(Gym, gym_id))
            self.assertEqual(db.scalar(select(Notif.id).where(Notif.gym_id == gym_id)), None)

    # ------------------------------------------------------------ admin master access
    def seeded_gym(self):
        gym_id, owner, email = self.new_gym()
        self.assertEqual(self.add_member(owner, 1, "9822222222").status_code, 200)
        self.assertEqual(self.add_member(owner, 2, "9833333333").status_code, 200)
        members = self.http.get("/api/members", headers=owner).json()
        self.assertEqual(self.http.post(f"/api/members/{members[0]['id']}/checkin", headers=owner).status_code, 200)
        return gym_id, owner, email

    def test_master_sees_every_detail_and_staff_and_owners_cannot(self):
        gym_id, owner, email = self.seeded_gym()
        base = f"/api/admin/gyms/{gym_id}"
        members = self.http.get(base + "/members", headers=self.master).json()
        self.assertEqual(members["total"], 2)
        self.assertEqual({m["phone"] for m in members["members"]}, {"919822222222", "919833333333"})   # full, unmasked
        self.assertEqual(self.http.get(base + "/members?q=Member 2", headers=self.master).json()["total"], 1)
        payments = self.http.get(base + "/payments", headers=self.master).json()
        self.assertEqual((payments["total"], payments["total_amount"]), (2, 1000))
        self.assertEqual(self.http.get(base + "/attendance", headers=self.master).json()["total"], 1)
        users = self.http.get(base + "/users", headers=self.master).json()
        self.assertEqual([u["email"] for u in users], [email])
        everyone = self.http.get("/api/admin/users?q=" + email, headers=self.master).json()
        self.assertEqual(everyone["total"], 1)
        detail = self.http.get(f"/api/admin/users/{everyone['users'][0]['id']}", headers=self.master).json()
        self.assertEqual(detail["gym"]["plan_status"], "ACTIVE")
        for body in (users, everyone, detail):   # secrets never leave the server
            text = json.dumps(body)
            self.assertNotIn('"pw"', text)
            self.assertNotIn("secret", text.lower())
            self.assertNotIn("$", users[0]["email"])
        # not for gym owners, not for platform staff (even with gyms_view)
        staff_email = f"ps-{self.tag}@x.test"
        self.assertEqual(self.http.post("/api/admin/staff", headers=self.master, json={"email": staff_email, "password": "PlatformStaff@123", "role": "Billing"}).status_code, 200)
        platform_staff = self.login(staff_email, "PlatformStaff@123")
        self.assertEqual(self.http.get("/api/admin/gyms", headers=platform_staff).status_code, 200)   # existing overview still works
        for path in ("/members", "/payments", "/attendance", "/users", "/backup.xlsx", "/backup.json", "/members-import.csv"):
            self.assertEqual(self.http.get(base + path, headers=owner).status_code, 403, path)
            self.assertEqual(self.http.get(base + path, headers=platform_staff).status_code, 403, path)
        self.assertEqual(self.http.get("/api/admin/users", headers=platform_staff).status_code, 403)
        self.assertEqual(self.http.get(base + "/members").status_code, 401)
        self.assertEqual(self.http.get("/api/admin/gyms/999999/members", headers=self.master).status_code, 404)
        detail = self.http.get(base, headers=self.master).json()
        self.assertEqual(detail["subscription"]["status"], "ACTIVE")
        self.assertEqual(len(detail["billing"]), 0)   # admin-granted, no gateway payment

    def test_full_backup_downloads_and_is_audited(self):
        from openpyxl import load_workbook
        gym_id, owner, email = self.seeded_gym()
        base = f"/api/admin/gyms/{gym_id}"
        r = self.http.get(base + "/backup.xlsx", headers=self.master)
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["content-disposition"])
        book = load_workbook(io.BytesIO(r.content))
        for sheet in ("Gym", "Users", "Members", "Payments", "Attendance", "GymPilot billing", "Support tickets", "Automation jobs", "Audit log"):
            self.assertIn(sheet, book.sheetnames)
        self.assertEqual(book["Members"].max_row, 3)
        self.assertEqual(book["Payments"].max_row, 3)
        self.assertEqual(book["Attendance"].max_row, 2)
        self.assertEqual(book["Users"]["B2"].value, email)
        j = self.http.get(base + "/backup.json", headers=self.master).json()
        self.assertEqual(j["format"], "gympilot-gym-backup/1")
        self.assertEqual(len(j["tables"]["Members"]), 2)
        self.assertNotIn("pbkdf2", json.dumps(j))
        csv_text = self.http.get(base + "/members-import.csv", headers=self.master).text
        self.assertTrue(csv_text.startswith("name,phone,plan,join_date,expiry,amount"))
        # the CSV is accepted by the owner's own Import page (round trip into a fresh gym)
        _, other_owner, _ = self.new_gym()
        pre = self.http.post("/api/import", headers=other_owner, json={"csv": csv_text, "confirm": True}).json()
        self.assertEqual((pre["valid"], pre["imported"]), (2, 2))
        with SL() as db:
            actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.gym_id == gym_id))]
        self.assertEqual(actions.count("ADMIN_EXPORTED_GYM_BACKUP"), 3)

    def test_backup_neutralises_spreadsheet_formulas(self):
        from openpyxl import load_workbook
        gym_id, owner, _ = self.new_gym()
        self.http.post("/api/members", headers=owner, json={"name": "=HYPERLINK(\"http://x\")", "phone": "9844444444", "plan": "Monthly"})
        book = load_workbook(io.BytesIO(self.http.get(f"/api/admin/gyms/{gym_id}/backup.xlsx", headers=self.master).content))
        self.assertTrue(book["Members"]["C2"].value.startswith("'="))


if __name__ == "__main__":
    unittest.main()
