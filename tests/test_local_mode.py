"""Local vs deployed behaviour: simulated payments, QR links, tolerant .env loading, tolerant Exotel input."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_plan_enforcement as _pe
from gympilot_core import runtime
from gympilot_core.integrations.exotel.schemas import ExotelSettingsInput


def req(host, base=None):
    return SimpleNamespace(headers={"host": host}, base_url=base or f"http://{host}/")


class RuntimeTests(unittest.TestCase):
    def test_environment_detection(self):
        with patch.dict(os.environ, {"APP_ENV": ""}):
            self.assertTrue(runtime.is_local(req("127.0.0.1:8000")))
            self.assertTrue(runtime.is_local(req("192.168.1.20:8000")))
            self.assertFalse(runtime.is_local(req("gympilot.example.com")))      # a public site is never local by accident
            self.assertFalse(runtime.is_local(req("abc.ngrok-free.dev")))
        with patch.dict(os.environ, {"APP_ENV": "production"}):
            self.assertFalse(runtime.is_local(req("localhost:8000")))
        with patch.dict(os.environ, {"APP_ENV": "local"}):
            self.assertTrue(runtime.is_local(req("gympilot.example.com")))

    def test_qr_base_url_ignores_a_dead_tunnel_when_local(self):
        env = {"APP_ENV": "local", "PUBLIC_URL": "https://dead.ngrok-free.dev"}
        with patch.dict(os.environ, env), patch("gympilot_core.runtime.lan_ip", return_value="192.168.1.20"):
            self.assertEqual(runtime.site_url(req("localhost:8000")), "http://192.168.1.20:8000")
        with patch.dict(os.environ, {"APP_ENV": "production", "PUBLIC_URL": "https://gym.example.com"}):
            self.assertEqual(runtime.site_url(req("localhost:8000")), "https://gym.example.com")

    def test_env_file_with_pasted_multiline_json_loads_cleanly(self):
        key = {"type": "service_account", "private_key": "-----BEGIN PRIVATE KEY-----\nAB\nCD\n-----END PRIVATE KEY-----\n", "client_email": "a@b.iam.gserviceaccount.com"}
        pretty = json.dumps(key, indent=2)
        text = f"FOO=1\nGOOGLE_SA_JSON={pretty}\n\nBAR=two\n# comment\n"
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {}, clear=False):
            path = os.path.join(d, ".env")
            open(path, "w").write(text)
            for k in ("FOO", "BAR", "GOOGLE_SA_JSON"):
                os.environ.pop(k, None)
            self.assertTrue(runtime.load_env_file(path))
            self.assertEqual(os.environ["BAR"], "two")
            self.assertEqual(json.loads(os.environ["GOOGLE_SA_JSON"]), key)
            for k in ("FOO", "BAR", "GOOGLE_SA_JSON"):
                os.environ.pop(k, None)

    def test_exotel_accepts_dashed_caller_id_and_flow_url(self):
        x = ExotelSettingsInput(caller_id="079-485-02630", flow_apps={"hi": "http://my.exotel.com/acme/exoml/start_voice/1414274"})
        self.assertEqual(x.caller_id, "07948502630")
        self.assertEqual(x.flow_apps, {"hi": "1414274"})


class SimulatedPaymentTests(_pe.PlanEnforcementTests):
    def test_local_checkout_is_simulated_and_never_calls_razorpay(self):
        gid, owner, _ = self.new_gym(subscribed=False)
        env = {"APP_ENV": "local", "RAZORPAY_KEY_ID": "rzp_live_x", "RAZORPAY_KEY_SECRET": "s"}
        with patch.dict(os.environ, env), patch("extras.requests.request") as rz:
            self.assertEqual(self.http.get("/api/subscription", headers=owner).json()["payment_mode"], "simulated")
            c = self.http.post("/api/subscription/checkout", headers=owner, json={"plan_id": self.plan_id})
            self.assertEqual(c.status_code, 200, c.text)
            d = c.json(); self.assertEqual(d["mode"], "simulated"); self.assertTrue(d["order_id"].startswith("sim_"))
            rz.assert_not_called()
            bad = self.http.post("/api/subscription/simulate", headers=owner, json={"payment_id": d["payment_id"], "outcome": "failure"})
            self.assertEqual(bad.json()["status"], "FAILED")
            d = self.http.post("/api/subscription/checkout", headers=owner, json={"plan_id": self.plan_id}).json()
            ok = self.http.post("/api/subscription/simulate", headers=owner, json={"payment_id": d["payment_id"], "outcome": "success"})
            self.assertEqual(ok.json()["status"], "PAID")
            self.assertEqual(self.http.get("/api/subscription", headers=owner).json()["status"], "ACTIVE")

    def test_production_never_simulates(self):
        gid, owner, _ = self.new_gym(subscribed=False)
        with patch.dict(os.environ, {"APP_ENV": "production", "RAZORPAY_KEY_ID": "", "RAZORPAY_KEY_SECRET": ""}):
            self.assertEqual(self.http.get("/api/subscription", headers=owner).json()["payment_mode"], "off")
            self.assertEqual(self.http.post("/api/subscription/checkout", headers=owner, json={"plan_id": self.plan_id}).status_code, 503)
            self.assertEqual(self.http.post("/api/subscription/simulate", headers=owner, json={"payment_id": 1, "outcome": "success"}).status_code, 403)


for _n in dir(SimulatedPaymentTests):
    if _n.startswith("test_") and _n not in SimulatedPaymentTests.__dict__:
        setattr(SimulatedPaymentTests, _n, None)
del _pe

if __name__ == "__main__":
    unittest.main()
