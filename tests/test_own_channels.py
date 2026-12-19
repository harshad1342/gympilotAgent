"""Each gym sends from its OWN e-mail address, WhatsApp number and Exotel account: never GymPilot's."""
import os
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import select

from tests import test_plan_enforcement as _pe
import app as gp
import extras
from gympilot_core import daily_report
from gympilot_core.database import SL
from gympilot_core.models import Gym

ENV = {"WA_SKIP_CHECK": "1", "WA_MOCK": "", "ALLOW_PLATFORM_CHANNELS": "", "WA_TOKEN": "platform", "WA_PHONE_ID": "999",
       "REPORT_TEST_EMAIL": "everyone@platform.test", "SMTP_HOST": "smtp.platform.test", "SMTP_USER": "relay@gympilot.test"}


class OwnChannelTests(_pe.PlanEnforcementTests):
    def report_switch(self, owner, on):
        body = {"wa_on": True, "call_on": True, "paused": False, "q_start": 9, "q_end": 20, "inactive_days": 7, "report_on": on}
        r = self.http.put("/api/settings", headers=owner, json=body); self.assertEqual(r.status_code, 200, r.text)

    # ---- daily report ----
    def test_report_goes_to_registered_email_and_switch_works(self):
        gid, owner, email = self.new_gym()
        with patch.dict(os.environ, ENV), SL() as db:
            g = db.get(Gym, gid)
            self.assertEqual(daily_report.owner_email(db, g), (email, "owner login email"))   # test override is ignored
            self.report_switch(owner, False)
            db.refresh(g); self.assertIsNone(daily_report.deliver_due(db, g, lambda *a: True))   # switched off: nothing is sent
            sent = []
            self.report_switch(owner, True); db.refresh(g)
            with patch("gympilot_core.daily_report.report_hour", return_value=0):
                daily_report.deliver_due(db, g, lambda to, *a: sent.append(to) or True)
            self.assertEqual(sent, [email])

    def test_platform_relay_sets_reply_to_owner_and_own_mailbox_is_used_when_connected(self):
        gid, owner, email = self.new_gym()
        with patch.dict(os.environ, ENV), patch("extras.mail", return_value=True) as m, SL() as db:
            g = db.get(Gym, gid); extras.report_mailer_for(db, g)(email, "s", "t", "<p>t</p>")
            self.assertEqual(m.call_args.kwargs["reply_to"], email); self.assertIn("via GymPilot", m.call_args.kwargs["from_name"])
            self.assertIsNone(m.call_args.kwargs["smtp"])
            with patch.dict(os.environ, {"MAIL_SKIP_CHECK": "1"}):
                r = self.http.put("/api/report-mail", headers=owner, json={"host": "smtp.gmail.com", "port": 587, "username": email, "password": "app-pass", "from_addr": email})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertNotIn("app-pass", self.http.get("/api/report-mail", headers=owner).text)
            extras.report_mailer_for(db, g)(email, "s", "t", "<p>t</p>")
            self.assertEqual(m.call_args.kwargs["smtp"]["from"], email); self.assertEqual(m.call_args.kwargs["smtp"]["password"], "app-pass")
            self.assertIsNone(m.call_args.kwargs["reply_to"])

    # ---- WhatsApp ----
    def test_whatsapp_uses_only_the_gyms_own_number(self):
        a, owner_a, _ = self.new_gym(); b, _, _ = self.new_gym()
        with patch.dict(os.environ, ENV):
            self.assertFalse(self.http.get("/api/whatsapp", headers=owner_a).json()["connected"])
            with self.assertRaises(gp.WANotConnected):   # the platform WA_TOKEN is present and is still not used
                gp.wa_post(a, "919800000001", ["x"])
            r = self.http.put("/api/whatsapp", headers=owner_a, json={"phone_number_id": "111", "token": "tok-a", "template": "gym_alert"})
            self.assertEqual(r.status_code, 200, r.text)
            ok = Mock(); ok.json.return_value = {"messages": [{"id": "wamid.1"}]}
            with patch("app.requests.post", return_value=ok) as post:
                self.assertEqual(gp.wa_post(a, "919800000001", ["x"]), "meta:wamid.1")
                self.assertIn("/111/messages", post.call_args.args[0]); self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer tok-a")
                with self.assertRaises(gp.WANotConnected): gp.wa_post(b, "919800000002", ["x"])   # gym B has nothing connected
            self.assertTrue(self.http.get("/api/whatsapp", headers=owner_a).json()["connected"])
            self.assertTrue(extras.wa_ready(a)); self.assertFalse(extras.wa_ready(b))

    def test_exotel_never_uses_a_platform_account(self):
        from gympilot_core.integrations.exotel import service
        gid, _, _ = self.new_gym()
        with patch.dict(os.environ, {"EXOTEL_SID": "platform", "EXOTEL_API_KEY": "k", "EXOTEL_API_TOKEN": "t"}), SL() as db:
            self.assertTrue(service.not_ready_reason(service.settings_for(db, gid)))   # not connected, platform env ignored

for _n in dir(OwnChannelTests):   # reuse the helpers only; do not re-run the base class tests
    if _n.startswith("test_") and _n not in OwnChannelTests.__dict__:
        setattr(OwnChannelTests, _n, None)

del _pe   # keep the base class out of this module so it is not collected twice


if __name__ == "__main__":
    unittest.main()
