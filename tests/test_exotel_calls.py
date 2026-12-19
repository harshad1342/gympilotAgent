"""Owner-managed Exotel: two gyms, two accounts. All provider traffic is mocked."""
import asyncio
import datetime as dt
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

import app
from gympilot_core.database import Base
from gympilot_core.integrations.exotel import callbacks, routes, service
from gympilot_core.integrations.exotel.schemas import ExotelCredentialsInput, ExotelSettingsInput
from gympilot_core.models import ExotelCallAttempt, ExotelSettings, Gym, Job, Member, Notif, User
from gympilot_core.routes.core import retry as retry_job

ENV = {"ENC_KEY": Fernet.generate_key().decode(), "EXOTEL_WEBHOOK_SECRET": "hook-secret",
       "PUBLIC_URL": "https://gym.example.test"}
POST = "gympilot_core.integrations.exotel.client.requests.post"
GET = "gympilot_core.integrations.exotel.client.requests.get"
NOON_IST = dt.datetime(2026, 12, 17, 6, 30)


def ok(sid="sid-1"):
    r = Mock(status_code=200)
    r.json.return_value = {"Call": {"Sid": sid, "Status": "in-progress"}}
    return r


class Base2(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        clock = patch("gympilot_core.integrations.exotel.service.now", return_value=NOON_IST)
        clock.start()
        self.addCleanup(clock.stop)
        app._lg.clear()
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.db = sessionmaker(engine, expire_on_commit=False)()
        self.addCleanup(self.db.close)
        self.a, self.ma, self.ja = self.make("A")
        self.b, self.mb, self.jb = self.make("B")

    def make(self, tag):
        gym = Gym(name=f"Gym {tag}", public_id=f"GYM-{tag}", q_start=0, q_end=24, call_limit=200, call_on=True,
                  paused=False, suspended=False)
        self.db.add(gym)
        self.db.flush()
        member = Member(gym_id=gym.id, code=f"M-{tag}", name=f"Member {tag}", phone="919999999999", plan="Monthly",
                        join_date=app.today(), expiry=app.today() + dt.timedelta(30), consent_call=True,
                        consent_wa=True, opted_out=False)
        self.db.add(member)
        self.db.flush()
        job = self.job(gym, member, "1")
        return gym, member, job

    def job(self, gym, member, ref):
        job = Job(gym_id=gym.id, member_id=member.id, kind="CALL", purpose="TEST", ref=ref, key=f"T:{ref}:{member.id}",
                  text="x", status="PENDING", run_at=app.now() - dt.timedelta(minutes=1), created=app.now())
        self.db.add(job)
        self.db.commit()
        return job

    def configure(self, gym, tag, **extra):
        body = ExotelSettingsInput(exotel_sid=f"sid{tag}", api_key=f"key-{tag}", api_token=f"token-{tag}",
                                   caller_id="08047000000" if tag == "A" else "08047111111", is_enabled=True,
                                   flow_apps={"hi": "111" if tag == "A" else "222"}, call_start_hour=9,
                                   call_end_hour=21, **extra)
        with patch(GET, return_value=Mock(status_code=200)):
            return routes.save_settings(body, gym, User(id=1, role="OWNER", email="o@x.test"), self.db)

    def run_worker(self, gym):
        with patch("extras.gym_verified", return_value=True):
            app.run_jobs(self.db, gym)

    def reload(self, row):
        self.db.refresh(row)
        return row

    def callback(self, job, status, sid="sid-1", token=None):
        token = service.callback_token(job.id) if token is None else token
        body = json.dumps({"CallSid": sid, "Status": status, "ConversationDuration": "12"}).encode()

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        req = Request({"type": "http", "method": "POST", "path": "/api/webhooks/call",
                       "query_string": f"token={token}".encode(),
                       "headers": [(b"content-type", b"application/json")]}, receive)
        return asyncio.run(callbacks.call_hook(req, self.db))


class TenantTests(Base2):
    def test_each_gym_dials_with_its_own_account_caller_id_and_flow(self):
        self.configure(self.a, "A")
        self.configure(self.b, "B")
        with patch(POST, side_effect=[ok("s-a"), ok("s-b")]) as post:
            self.run_worker(self.a)
            self.run_worker(self.b)
        for call, tag, app_id, caller in zip(post.call_args_list, "AB", ("111", "222"),
                                             ("08047000000", "08047111111")):
            self.assertIn(f"/Accounts/sid{tag}/Calls/connect.json", call.args[0])
            self.assertTrue(call.args[0].startswith("https://api.in.exotel.com/"))
            self.assertEqual(call.kwargs["auth"], (f"key-{tag}", f"token-{tag}"))
            self.assertEqual(call.kwargs["data"]["CallerId"], caller)
            self.assertTrue(call.kwargs["data"]["Url"].endswith(f"/sid{tag}/exoml/start_voice/{app_id}"))
        self.assertEqual(self.reload(self.ja).status, "DISPATCHED")

    def test_unconfigured_gym_is_skipped_and_never_borrows_another_account(self):
        self.configure(self.a, "A")
        with patch.dict(os.environ, {"EXOTEL_SID": "platform", "EXOTEL_KEY": "k", "EXOTEL_TOKEN": "t"}), \
                patch(POST) as post:
            self.run_worker(self.b)
        post.assert_not_called()
        self.assertEqual(self.reload(self.jb).status, "SKIPPED")
        self.assertIn("setup is required", self.jb.error)
        self.assertTrue(self.db.scalar(select(Notif.id).where(Notif.gym_id == self.b.id)))

    def test_secrets_are_encrypted_and_never_returned(self):
        shown = json.dumps(self.configure(self.a, "A"))
        row = service.settings_for(self.db, self.a.id)
        self.assertNotIn("token-A", row.encrypted_api_token + shown)
        self.assertNotIn("key-A", row.encrypted_api_key + shown)
        self.assertIsNone(service.settings_for(self.db, self.b.id))
        self.assertFalse(routes.get_settings(self.b, self.db)["configured"])

    def test_another_gyms_account_sid_is_refused(self):
        self.configure(self.a, "A")
        with self.assertRaises(HTTPException) as err:
            self.configure(self.b, "A")
        self.assertEqual(err.exception.status_code, 409)

    def test_missing_encryption_key_stores_nothing(self):
        with patch.dict(os.environ, {"ENC_KEY": ""}), self.assertRaises(HTTPException):
            self.configure(self.a, "A")
        self.assertIsNone(service.settings_for(self.db, self.a.id))

    def test_rejected_credentials_are_not_saved_and_error_hides_secrets(self):
        body = ExotelSettingsInput(exotel_sid="sidA", api_key="key-A", api_token="token-A")
        with patch(GET, return_value=Mock(status_code=401)), self.assertRaises(HTTPException) as err:
            routes.save_settings(body, self.a, User(id=1, role="OWNER", email="o@x.test"), self.db)
        self.assertNotIn("token-A", err.exception.detail)
        self.assertIsNone(service.settings_for(self.db, self.a.id))

    def test_testing_unsaved_values_does_not_change_saved_status(self):
        self.configure(self.a, "A")
        with patch(GET, return_value=Mock(status_code=401)):
            result = routes.test_connection(ExotelCredentialsInput(api_token="wrong"), self.a, self.db)
        self.assertEqual(result["status"], "INVALID")
        self.assertEqual(service.settings_for(self.db, self.a.id).connection_status, "CONNECTED")

    def test_history_is_tenant_scoped_and_masks_phone(self):
        self.configure(self.a, "A")
        with patch(POST, return_value=ok()):
            self.run_worker(self.a)
        mine = routes.call_history(gym=self.a, db=self.db)
        self.assertEqual(mine["usage"]["calls"], 1)
        self.assertNotIn("919999999999", json.dumps(mine))
        self.assertEqual(routes.call_history(gym=self.b, db=self.db)["calls"], [])

    def test_staff_cannot_reach_exotel_routes(self):
        for method in ("GET", "PUT", "POST", "DELETE"):
            self.assertFalse(app.staff_ok(["view", "add", "payments", "attendance"], method, "/api/exotel"))


class RuleTests(Base2):
    def setUp(self):
        super().setUp()
        self.configure(self.a, "A")

    def assert_not_dialled(self, status):
        with patch(POST) as post:
            self.run_worker(self.a)
        post.assert_not_called()
        self.assertEqual(self.reload(self.ja).status, status)

    def test_disabled(self):
        service.settings_for(self.db, self.a.id).is_enabled = False
        self.db.commit()
        self.assert_not_dialled("SKIPPED")

    def test_opted_out(self):
        self.ma.opted_out = True
        self.db.commit()
        self.assert_not_dialled("SKIPPED")

    def test_outside_hours_stays_queued(self):
        with patch("gympilot_core.integrations.exotel.service.now", return_value=dt.datetime(2026, 12, 17, 20, 0)):
            self.assert_not_dialled("PENDING")

    def test_daily_member_limit(self):
        second = self.job(self.a, self.ma, "2")
        with patch(POST, return_value=ok()) as post:
            self.run_worker(self.a)
        post.assert_called_once()
        self.assertEqual(self.reload(second).status, "PENDING")

    def test_second_pass_does_not_dial_twice(self):
        with patch(POST, return_value=ok()) as post:
            self.run_worker(self.a)
            self.run_worker(self.a)
        post.assert_called_once()

    def test_invalid_credentials_mark_integration_and_stop_dialling(self):
        second = self.job(self.a, self.ma, "2")
        with patch(POST, return_value=Mock(status_code=401)) as post:
            self.run_worker(self.a)
        post.assert_called_once()
        self.assertEqual(service.settings_for(self.db, self.a.id).connection_status, "INVALID")
        self.assertEqual(self.reload(second).status, "SKIPPED")

    def test_ambiguous_failures_are_never_retried(self):
        for failure in ({"return_value": Mock(status_code=503)}, {"side_effect": requests.ReadTimeout()}):
            with self.subTest(failure=failure):
                self.ja.status = "PENDING"
                self.db.query(ExotelCallAttempt).delete()
                self.db.commit()
                with patch(POST, **failure):
                    self.run_worker(self.a)
                self.assertEqual(self.reload(self.ja).status, "FAILED")
                self.assertEqual(self.ja.provider_status, "dispatch_outcome_unknown")
        with self.assertRaises(HTTPException):
            retry_job(self.ja.id, self.a, self.db)

    def test_unreachable_provider_retries_with_a_bound(self):
        with patch(POST, side_effect=requests.ConnectTimeout()):
            self.run_worker(self.a)
        self.assertEqual((self.reload(self.ja).status, self.ja.tries), ("RETRYING", 1))
        self.ja.tries, self.ja.run_at = 2, app.now()
        self.db.query(ExotelCallAttempt).delete()
        self.db.commit()
        with patch(POST, side_effect=requests.ConnectTimeout()):
            self.run_worker(self.a)
        self.assertEqual(self.reload(self.ja).status, "FAILED")

    def test_http_callback_url_blocks_dialling(self):
        with patch.dict(os.environ, {"PUBLIC_URL": "http://localhost"}), patch(POST) as post:
            self.run_worker(self.a)
        post.assert_not_called()


class CallbackTests(Base2):
    def setUp(self):
        super().setUp()
        self.configure(self.a, "A")
        with patch(POST, return_value=ok()) as post:
            self.run_worker(self.a)
        self.url = post.call_args.kwargs["data"]["StatusCallback"]

    def test_dispatch_url_carries_a_valid_token(self):
        token = parse_qs(urlsplit(self.url).query)["token"][0]
        self.assertTrue(service.valid_callback_token(token, self.ja.id))

    def test_completed_is_idempotent_and_recorded(self):
        self.assertEqual(self.callback(self.ja, "completed")["status"], "SENT")
        self.assertTrue(self.callback(self.ja, "completed")["duplicate"])
        attempt = self.db.scalar(select(ExotelCallAttempt))
        self.assertEqual((attempt.status, attempt.duration), ("completed", 12))

    def test_busy_schedules_one_retry(self):
        self.callback(self.ja, "busy")
        self.assertTrue(self.callback(self.ja, "busy")["duplicate"])
        self.assertEqual((self.reload(self.ja).status, self.ja.tries), ("RETRYING", 1))

    def test_retry_limit(self):
        self.ja.tries = 2
        self.db.commit()
        self.assertEqual(self.callback(self.ja, "no-answer")["status"], "FAILED")

    def test_another_gyms_token_cannot_update_this_call(self):
        for token, code in ((service.callback_token(self.jb.id), 404), (f"{self.ja.id}.1.bad", 403), ("", 403)):
            with self.assertRaises(HTTPException) as err:
                self.callback(self.ja, "completed", token=token)
            self.assertEqual(err.exception.status_code, code)
        self.assertEqual(self.reload(self.ja).status, "DISPATCHED")


if __name__ == "__main__":
    unittest.main()
