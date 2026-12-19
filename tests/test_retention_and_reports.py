"""Retention rules (7-day inactivity, 4/3/2/1-day expiry reminders, stop after expiry) and the 9 PM owner report."""

import datetime as dt
import os
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app
import extras
from gympilot_core import daily_report, reminders
from gympilot_core.database import Base, ensure_columns
from gympilot_core.models import Attendance, DailyReport, Gym, Job, Member, Payment, User

TODAY = dt.date(2026, 12, 8)


class PureRuleTests(unittest.TestCase):
    def test_expiry_reminders_fire_only_4_3_2_and_1_days_before(self):
        fired = []
        for left in range(-5, 12):
            plans = reminders.plan_for_member(TODAY, TODAY + dt.timedelta(days=left), TODAY, 7, True, True, True, True)
            if any(p[0] == "EXP" for p in plans):
                fired.append(left)
        self.assertEqual(fired, [1, 2, 3, 4])

    def test_nothing_is_queued_after_expiry(self):
        long_gone = TODAY - dt.timedelta(days=60)
        for days_expired in (1, 2, 3, 10):
            expiry = TODAY - dt.timedelta(days=days_expired)
            self.assertEqual(reminders.plan_for_member(TODAY, expiry, long_gone, 7, True, True, True, True), [])

    def test_expiry_reminder_has_its_own_job_per_day(self):
        refs = {
            reminders.plan_for_member(TODAY, TODAY + dt.timedelta(days=d), TODAY, 7, True, True, True, True)[0][1]
            for d in (4, 3, 2, 1)
        }
        self.assertEqual(len(refs), 4)  # regression: one key per expiry date must not block the next reminder

    def test_expiry_call_is_only_one_day_before(self):
        def kinds(d):
            return reminders.plan_for_member(TODAY, TODAY + dt.timedelta(days=d), TODAY, 7, True, True, True, True)[0][3]

        self.assertEqual([kinds(4), kinds(3), kinds(2), kinds(1)], [("WA",), ("WA",), ("WA",), ("WA", "CALL")])

    def test_membership_reminder_template_variables(self):
        self.assertEqual(
            reminders.reminder_params("Rohit Sharma", "Monthly", TODAY + dt.timedelta(days=2), TODAY, 1500, "Power Gym"),
            ["Rohit", "Monthly", "10 Dec ko", "1500", "Power Gym"],
        )
        self.assertEqual(reminders.reminder_params("Asha", "Yearly", TODAY, TODAY, 9000, "G")[2], "aaj")

    def test_env_overrides_expiry_days_and_ignores_non_positive(self):
        with patch.dict(os.environ, {"EXPIRY_REMIND_DAYS": "5, 2, 0, -1, x", "EXPIRY_CALL_DAYS": ""}):
            self.assertEqual(reminders.expiry_days(), [5, 2, 0])
            self.assertEqual(reminders.expiry_call_days(), [])

    def test_inactivity_stages_are_windows_not_a_mass_blast(self):
        stage = lambda d: reminders.inactivity_stage(d, 7)
        self.assertEqual([stage(d) for d in (6, 7, 13, 14, 20, 21, 40)], [None, "INACT", "INACT", "INACT2", "INACT2", None, None])

    def test_seven_day_absence_queues_whatsapp_and_call(self):
        last = TODAY - dt.timedelta(days=7)
        plans = reminders.plan_for_member(TODAY, TODAY + dt.timedelta(days=60), last, 7, True, True, True, True)
        self.assertEqual([(p[0], p[3]) for p in plans], [("INACT", ("WA", "CALL"))])
        self.assertIn("7 days", plans[0][2])
        self.assertNotIn("\n", plans[0][2])

    def test_stale_jobs_are_detected(self):
        self.assertTrue(reminders.job_is_stale("EXP", "2026-12-10|2", dt.date(2027, 1, 10), TODAY, TODAY))  # renewed
        self.assertTrue(reminders.job_is_stale("EXP", "2026-12-07|1", dt.date(2026, 12, 7), TODAY, TODAY))  # expired
        self.assertFalse(reminders.job_is_stale("EXP", "2026-12-10|2", dt.date(2026, 12, 10), TODAY, TODAY))
        self.assertTrue(reminders.job_is_stale("INACT", "2026-12-01", dt.date(2027, 1, 1), TODAY, TODAY))  # visited since
        self.assertFalse(reminders.job_is_stale("EXP", "2026-12-10", dt.date(2026, 12, 10), TODAY, TODAY))  # legacy ref

    def test_reply_classification(self):
        self.assertEqual(reminders.classify_reply("STOP"), "STOP")
        self.assertEqual(reminders.classify_reply("please stop"), "STOP")
        self.assertEqual(reminders.classify_reply("Renew me"), "RENEW")
        self.assertEqual(reminders.classify_reply("I was travelling, will come Monday"), "REPLY")
        self.assertEqual(reminders.classify_reply("don't stop believing in my workout plan thanks"), "REPLY")


class DbCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(self.engine, expire_on_commit=False)()
        self.gym = Gym(name="Iron Temple", public_id="GYM-1", q_start=0, q_end=24)
        self.db.add(self.gym)
        self.db.flush()
        self.owner = User(gym_id=self.gym.id, email="owner@irontemple.test", pw="x", role="OWNER")
        self.db.add(self.owner)
        self.db.commit()
        self.patches = [
            patch("app.today", return_value=TODAY),
            patch("extras.today", return_value=TODAY),
            patch("extras.gym_verified", return_value=True),
            patch.dict(os.environ, {"WA_MOCK": "1"}),  # dev mock: no real WhatsApp number in unit tests
        ]
        for p in self.patches:
            p.start()
        self.env = patch.dict(os.environ, {"REPORT_TEST_EMAIL": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        for p in self.patches:
            p.stop()
        self.db.close()
        self.engine.dispose()

    def member(self, name, expiry_in=30, absent=0, phone=None, **kw):
        m = Member(
            gym_id=self.gym.id, code=f"M-{name}", name=name, phone=phone or "9198" + str(abs(hash(name)) % 10**8).zfill(8),
            plan="Monthly", amount=1000, join_date=TODAY - dt.timedelta(days=100), expiry=TODAY + dt.timedelta(days=expiry_in),
            last_visit=TODAY - dt.timedelta(days=absent), consent_wa=True, consent_call=True, **kw,
        )
        self.db.add(m)
        self.db.commit()
        return m

    def jobs(self, member=None):
        q = select(Job)
        if member:
            q = q.where(Job.member_id == member.id)
        return [(j.kind, j.purpose, j.status) for j in self.db.scalars(q.order_by(Job.id))]


class AgentFlowTests(DbCase):
    def test_seven_day_absence_sends_whatsapp_and_call_once(self):
        m = self.member("Rohit", absent=7)
        app.scan(self.db, self.gym)
        app.scan(self.db, self.gym)  # second pass must not duplicate
        self.assertEqual(self.jobs(m), [("WA", "INACT", "PENDING"), ("CALL", "INACT", "PENDING")])
        app.run_jobs(self.db, self.gym)
        self.assertEqual(self.jobs(m), [("WA", "INACT", "SENT"), ("CALL", "INACT", "SKIPPED")])  # WA mock; no Exotel account linked

    def test_both_expiry_reminders_are_sent(self):
        m = self.member("Asha", expiry_in=4)
        sent_days = []
        for day_offset in range(0, 6):
            current = TODAY + dt.timedelta(days=day_offset)
            with patch("app.today", return_value=current):
                before = len(self.jobs(m))
                app.scan(self.db, self.gym)
                if len(self.jobs(m)) > before:
                    sent_days.append((m.expiry - current).days)
        self.assertEqual(sent_days, [4, 3, 2, 1])
        purposes = [j for j in self.jobs(m) if j[1] == "EXP"]
        self.assertEqual(len(purposes), 5)
        self.assertEqual(
            [(j.kind, j.purpose) for j in self.db.scalars(select(Job).where(Job.member_id == m.id, Job.purpose == "EXP"))],
            [("WA", "EXP"), ("WA", "EXP"), ("WA", "EXP"), ("WA", "EXP"), ("CALL", "EXP")],
        )

    def test_nothing_is_sent_once_membership_has_expired(self):
        m = self.member("Vik", expiry_in=-1, absent=3)
        app.scan(self.db, self.gym)
        self.assertEqual(self.jobs(m), [])

    def test_pending_reminder_is_skipped_if_membership_expires_before_send(self):
        m = self.member("Late", expiry_in=2, absent=0)
        app.scan(self.db, self.gym)
        self.assertEqual(len(self.jobs(m)), 1)
        with patch("app.today", return_value=TODAY + dt.timedelta(days=3)):
            app.run_jobs(self.db, self.gym)
        self.assertTrue(all(status == "SKIPPED" for _, _, status in self.jobs(m)))

    def test_renewal_cancels_reminders(self):
        m = self.member("Renewer", expiry_in=2)
        app.scan(self.db, self.gym)
        m.expiry = TODAY + dt.timedelta(days=90)
        self.db.commit()
        app.run_jobs(self.db, self.gym)
        self.assertTrue(all(status == "SKIPPED" for _, _, status in self.jobs(m)))

    def test_member_who_replied_is_not_phoned(self):
        m = self.member("Replier", absent=8)
        app.scan(self.db, self.gym)
        extras.handle_inbound(self.db, {"from": m.phone, "text": {"body": "Sorry, was travelling"}})
        self.db.commit()
        status = {(k, s) for k, _, s in self.jobs(m)}
        self.assertIn(("CALL", "CANCELLED"), status)
        self.assertNotIn(("CALL", "SENT"), status)
        self.assertIn("travelling", m.last_response_text)

    def test_stop_reply_opts_out_and_cancels_everything(self):
        m = self.member("Stopper", absent=7)
        app.scan(self.db, self.gym)
        self.assertEqual(extras.handle_inbound(self.db, {"from": m.phone, "text": {"body": "STOP"}}), "STOP")
        self.db.commit()
        self.assertTrue(m.opted_out)
        self.assertTrue(all(s == "CANCELLED" for _, _, s in self.jobs(m)))

    def test_no_consent_means_no_call(self):
        m = self.member("NoCall", absent=7)
        m.consent_call = False
        self.db.commit()
        app.scan(self.db, self.gym)
        self.assertEqual(self.jobs(m), [("WA", "INACT", "PENDING")])


class DailyReportTests(DbCase):
    def populate(self):
        a = self.member("Expiring Ed", expiry_in=2, absent=1)
        b = self.member("Absent Abe", absent=9)
        self.member("Gone Gina", expiry_in=-3, absent=20)
        self.db.add(Attendance(gym_id=self.gym.id, member_id=a.id, day=TODAY))
        self.db.add(Payment(gym_id=self.gym.id, member_id=a.id, amount=1500, paid_on=TODAY))
        self.db.commit()
        app.scan(self.db, self.gym)
        return a, b

    def test_report_content(self):
        self.populate()
        r = daily_report.build_report(self.db, self.gym, TODAY)
        self.assertEqual((r["checkins"], r["collection"], r["payments_count"]), (1, 1500, 1))
        self.assertEqual([x["name"] for x in r["expiring"]], ["Expiring Ed"])
        self.assertEqual([x["name"] for x in r["recently_expired"]], ["Gone Gina"])
        self.assertEqual([x["name"] for x in r["absent"]], ["Absent Abe"])
        subject, body, html = daily_report.render(r)
        self.assertIn("Iron Temple", subject)
        self.assertIn("Absent Abe", body)
        self.assertIn("Absent Abe", html)
        self.assertNotIn("\n\n\n\n", body)

    def test_recipient_defaults_to_gym_owner_email_and_can_be_overridden(self):
        self.assertEqual(daily_report.owner_email(self.db, self.gym), ("owner@irontemple.test", "owner login email"))
        self.gym.report_email = "manager@irontemple.test"
        self.assertEqual(daily_report.owner_email(self.db, self.gym)[0], "manager@irontemple.test")
        with patch.dict(os.environ, {"REPORT_TEST_EMAIL": "me@test.dev"}):   # a platform-wide override must never capture a gym's report
            self.assertEqual(daily_report.owner_email(self.db, self.gym)[0], "manager@irontemple.test")

    def test_report_is_sent_at_9pm_once_to_owner(self):
        sent = []
        mailer = lambda to, s, t, h: sent.append(to) or True
        at = lambda hour: patch("gympilot_core.daily_report.ist_now", return_value=dt.datetime.combine(TODAY, dt.time(hour, 5)))
        with at(20):
            self.assertIsNone(daily_report.deliver_due(self.db, self.gym, mailer))
        with at(21):
            log = daily_report.deliver_due(self.db, self.gym, mailer)
            self.assertEqual((log.status, log.recipient), ("SENT", "owner@irontemple.test"))
            self.assertIsNone(daily_report.deliver_due(self.db, self.gym, mailer))  # no duplicate
        with at(23):
            self.assertIsNone(daily_report.deliver_due(self.db, self.gym, mailer))
        self.assertEqual(sent, ["owner@irontemple.test"])

    def test_report_respects_gym_switch(self):
        mailer = lambda *a: True
        at = patch("gympilot_core.daily_report.ist_now", return_value=dt.datetime.combine(TODAY, dt.time(22, 5)))
        with at:
            self.gym.report_on = False
            self.assertIsNone(daily_report.deliver_due(self.db, self.gym, mailer))
            self.gym.report_on = True

    def test_smtp_failure_retries_then_gives_up_and_missing_smtp_is_not_a_failure(self):
        def boom(*a):
            raise RuntimeError("smtp down")

        log = daily_report.deliver(self.db, self.gym, boom, day=TODAY)
        self.assertEqual((log.status, log.attempts), ("RETRYING", 1))
        daily_report.deliver(self.db, self.gym, boom, day=TODAY)
        log = daily_report.deliver(self.db, self.gym, boom, day=TODAY)
        self.assertEqual(log.status, "FAILED")
        self.assertIn("daily report", log.body_text)  # content kept for the dashboard
        other = Gym(name="No SMTP", public_id="GYM-2")
        self.db.add(other)
        self.db.flush()
        self.db.add(User(gym_id=other.id, email="x@y.test", pw="x", role="OWNER"))
        self.db.commit()
        log = daily_report.deliver(self.db, other, lambda *a: False, day=TODAY)
        self.assertEqual((log.status, log.attempts), ("NO_SMTP", 0))


    def test_whatsapp_summary_counts_match_the_guide(self):
        self.populate()
        self.assertEqual(daily_report.whatsapp_summary(self.db, self.gym, TODAY), ["8 Dec", "1", "1", "1", "1,500"])
        self.assertEqual(daily_report.inr(1234567), "12,34,567")

    def test_whatsapp_report_is_opt_in_and_sent_once(self):
        sent = []
        sender = lambda gym_id, phone, params, template: sent.append((phone, template)) or "mock"
        with patch("gympilot_core.daily_report.ist_now", return_value=dt.datetime.combine(TODAY, dt.time(21, 5))):
            self.assertIsNone(daily_report.deliver_whatsapp_due(self.db, self.gym, sender))  # no number set
            self.gym.report_phone = "919876543210"
            self.db.commit()
            self.assertEqual(daily_report.deliver_whatsapp_due(self.db, self.gym, sender).status, "MOCK")
            self.assertIsNone(daily_report.deliver_whatsapp_due(self.db, self.gym, sender))
        self.assertEqual(sent, [("919876543210", "owner_daily_report")])

    def test_html_report_escapes_member_input(self):
        self.member("<script>alert(1)</script>", absent=9)
        html = daily_report.render(daily_report.build_report(self.db, self.gym, TODAY))[2]
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)


class UpgradeTests(unittest.TestCase):
    def test_older_database_gets_new_columns_without_data_loss(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        with engine.begin() as c:  # the schema as shipped before this version
            c.execute(text("CREATE TABLE gyms (id INTEGER PRIMARY KEY, public_id VARCHAR, name VARCHAR NOT NULL, seq INTEGER, wa_on BOOLEAN, call_on BOOLEAN, paused BOOLEAN, suspended BOOLEAN, q_start INTEGER, q_end INTEGER, inactive_days INTEGER, call_limit INTEGER)"))
            c.execute(text("INSERT INTO gyms (id,public_id,name,seq,wa_on,call_on,paused,suspended,q_start,q_end,inactive_days,call_limit) VALUES (1,'GYM-1','Old Gym',0,1,1,0,0,9,20,7,200)"))
            c.execute(text("CREATE TABLE members (id INTEGER PRIMARY KEY, gym_id INTEGER, code VARCHAR, name VARCHAR, phone VARCHAR, plan VARCHAR, amount INTEGER, join_date DATE, expiry DATE, last_visit DATE, consent_wa BOOLEAN, consent_call BOOLEAN, opted_out BOOLEAN)"))
            c.execute(text("INSERT INTO members (id,gym_id,code,name,phone,plan,amount,join_date,expiry) VALUES (1,1,'M1','Old Member','919999999999','Monthly',0,'2026-01-01','2026-02-01')"))
        Base.metadata.create_all(engine)
        added = ensure_columns(engine)
        self.assertIn("gyms.report_on", added)
        self.assertIn("members.last_response_text", added)
        self.assertTrue(inspect(engine).has_table("daily_reports"))
        self.assertEqual(ensure_columns(engine), [])  # idempotent
        db = sessionmaker(engine)()
        gym = db.get(Gym, 1)
        self.assertEqual((gym.name, gym.report_on, gym.report_email), ("Old Gym", True, ""))
        member = db.get(Member, 1)
        self.assertEqual((member.name, member.last_response_text, member.last_response_at), ("Old Member", "", None))


if __name__ == "__main__":
    unittest.main()
