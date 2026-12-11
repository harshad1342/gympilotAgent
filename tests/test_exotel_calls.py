import asyncio
import json
import os
import unittest
from datetime import timedelta
from urllib.parse import urlencode
from unittest.mock import Mock, patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

import app
import extras
from gympilot_core.database import Base
from gympilot_core.models import Gym, Job, Member
from gympilot_core.routes.core import retry as retry_job
from gympilot_core.schemas import N8nJobCallback


class ExotelCallTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)
        self.db = self.Session()
        self.gym = Gym(
            name="Test Gym",
            public_id="GYM-TEST",
            q_start=0,
            q_end=24,
            call_limit=200,
            paused=False,
            suspended=False,
            call_on=True,
        )
        self.db.add(self.gym)
        self.db.flush()
        self.member = Member(
            gym_id=self.gym.id,
            code="MEM-TEST-1",
            name="Test Member",
            phone="919999999999",
            plan="Monthly",
            amount=0,
            join_date=app.today(),
            expiry=app.today() + timedelta(days=30),
            consent_call=True,
            consent_wa=True,
            opted_out=False,
        )
        self.db.add(self.member)
        self.db.flush()
        self.job = Job(
            gym_id=self.gym.id,
            member_id=self.member.id,
            kind="CALL",
            purpose="TEST",
            ref="",
            key="CALL:TEST:1",
            text="Test call",
            status="PENDING",
            run_at=app.now() - timedelta(minutes=1),
            created=app.now(),
        )
        self.db.add(self.job)
        self.db.commit()
        self.credentials = {
            "EXOTEL_SID": "test-account",
            "EXOTEL_KEY": "test-key",
            "EXOTEL_TOKEN": "test-token",
            "EXOTEL_CALLER_ID": "test-caller",
            "EXOTEL_FLOW_URL": "https://flow.example.test",
            "EXOTEL_WEBHOOK_SECRET": "test-webhook-secret",
            "PUBLIC_URL": "https://gym.example.test",
            "N8N_WEBHOOK_URL": "https://n8n.example.test/webhook/jobs",
            "N8N_SECRET": "test-n8n-secret",
        }

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def request(self, job_id, call_sid, status, token=None, legacy_secret=None, content_type="application/json"):
        query = {}
        if token is not None:
            query["token"] = token
        if legacy_secret is not None:
            query["secret"] = legacy_secret
        fields = {"CallSid": call_sid, "Status": status}
        header_content_type = content_type
        if content_type == "application/json":
            body = json.dumps(fields).encode()
        elif content_type == "application/x-www-form-urlencoded":
            body = urlencode(fields).encode()
        elif content_type == "multipart/form-data":
            boundary = "gympilot-test-boundary"
            header_content_type += "; boundary=" + boundary
            body = b"".join(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                    f"{value}\r\n"
                ).encode()
                for key, value in fields.items()
            ) + f"--{boundary}--\r\n".encode()
        else:
            body = b"{}"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/api/webhooks/call",
            "raw_path": b"/api/webhooks/call",
            "query_string": urlencode(query).encode(),
            "headers": [(b"content-type", header_content_type.encode())],
            "client": ("127.0.0.1", 12345),
            "server": ("gym.example.test", 443),
        }
        received = False

        async def receive():
            nonlocal received
            if received:
                return {"type": "http.disconnect"}
            received = True
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(scope, receive)

    def callback(self, status, token=None, call_sid="test-call-sid", secret="test-webhook-secret"):
        with patch.dict(os.environ, {"EXOTEL_WEBHOOK_SECRET": secret}, clear=False):
            callback_token = token or app.exotel_callback_token(self.job.id)
            request = self.request(self.job.id, call_sid, status, token=callback_token)
            return asyncio.run(extras.call_hook(request, self.db))

    def run_worker(self):
        with patch("extras.gym_verified", return_value=True):
            app.run_jobs(self.db, self.gym)

    def test_direct_dispatch_saves_call_sid_and_does_not_use_n8n(self):
        response = Mock(status_code=200)
        response.json.return_value = {"Call": {"Sid": "test-call-sid", "Status": "in-progress"}}
        with patch.dict(os.environ, self.credentials, clear=False), patch("app.requests.post", return_value=response) as post:
            self.run_worker()

        post.assert_called_once()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "DISPATCHED")
        self.assertEqual(self.job.provider, "exotel:test-call-sid")
        self.assertEqual(self.job.provider_status, "in-progress")
        self.assertIsNotNone(self.job.dispatch_started_at)
        self.assertIsNotNone(self.job.dispatched_at)
        self.assertIn("StatusCallbackContentType", post.call_args.kwargs["data"])
        self.assertEqual(post.call_args.kwargs["data"]["StatusCallbackEvents"], "terminal")
        self.assertIn("token=", post.call_args.kwargs["data"]["StatusCallback"])

    def test_second_worker_pass_does_not_dispatch_call_twice(self):
        response = Mock(status_code=200)
        response.json.return_value = {"Call": {"Sid": "test-call-sid", "Status": "in-progress"}}
        with patch.dict(os.environ, self.credentials, clear=False), patch("app.requests.post", return_value=response) as post:
            self.run_worker()
            self.run_worker()
        post.assert_called_once()

    def test_exotel_api_failure_retries_without_sensitive_error_details(self):
        response = Mock(status_code=400)
        with patch.dict(os.environ, self.credentials, clear=False), patch("app.requests.post", return_value=response):
            self.run_worker()

        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "RETRYING")
        self.assertEqual(self.job.tries, 1)
        self.assertEqual(self.job.provider_status, "dispatch_failed")
        self.assertNotIn("test-token", self.job.error)
        self.assertNotIn(self.member.phone, self.job.error)

    def test_retry_limit_stops_repeated_exotel_api_failures(self):
        self.job.tries = 2
        self.db.commit()
        with patch.dict(os.environ, self.credentials, clear=False), patch(
            "app.requests.post", return_value=Mock(status_code=400)
        ):
            self.run_worker()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "FAILED")
        self.assertEqual(self.job.tries, 3)

    def test_ambiguous_provider_failure_is_not_retried(self):
        response = Mock(status_code=503)
        with patch.dict(os.environ, self.credentials, clear=False), patch("app.requests.post", return_value=response):
            self.run_worker()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "FAILED")
        self.assertEqual(self.job.tries, 0)
        self.assertEqual(self.job.provider_status, "dispatch_outcome_unknown")
        self.assertIn("Manual review", self.job.error)

    def test_missing_public_https_callback_prevents_real_call(self):
        credentials = dict(self.credentials, PUBLIC_URL="http://localhost:8000")
        with patch.dict(os.environ, credentials, clear=False), patch("app.requests.post") as post:
            self.run_worker()
        post.assert_not_called()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "RETRYING")
        self.assertIn("HTTPS", self.job.error)

    def test_partial_exotel_credentials_do_not_fall_back_to_mock(self):
        credentials = {name: "" for name in (
            "EXOTEL_SID", "EXOTEL_KEY", "EXOTEL_TOKEN", "EXOTEL_CALLER_ID", "EXOTEL_FLOW_URL"
        )}
        credentials["EXOTEL_SID"] = "partially-configured"
        with patch.dict(os.environ, credentials, clear=False), patch("app.requests.post") as post:
            self.run_worker()
        post.assert_not_called()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "RETRYING")
        self.assertEqual(self.job.provider_status, "dispatch_failed")
        self.assertNotEqual(self.job.provider, "mock")

    def test_missing_exotel_credentials_use_identified_mock_provider(self):
        credentials = {name: "" for name in (
            "EXOTEL_SID", "EXOTEL_KEY", "EXOTEL_TOKEN", "EXOTEL_CALLER_ID", "EXOTEL_FLOW_URL"
        )}
        with patch.dict(os.environ, credentials, clear=False), patch("app.requests.post") as post:
            self.run_worker()
        post.assert_not_called()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "SENT")
        self.assertEqual(self.job.provider, "mock")
        self.assertEqual(self.job.provider_status, "mock")

    def test_expired_dispatch_claim_is_not_automatically_retried(self):
        self.job.status = "DISPATCHING"
        self.job.provider = "exotel-dispatching"
        self.job.dispatch_started_at = app.now() - timedelta(minutes=16)
        self.db.commit()
        with patch("extras.gym_verified", return_value=True), patch("app.requests.post") as post:
            app.run_jobs(self.db, self.gym)
        post.assert_not_called()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "FAILED")
        self.assertEqual(self.job.provider_status, "dispatch_outcome_unknown")

    def test_manual_retry_rejects_an_unknown_call_outcome(self):
        self.job.status = "FAILED"
        self.job.provider_status = "dispatch_outcome_unknown"
        self.db.commit()
        with self.assertRaises(HTTPException) as raised:
            retry_job(self.job.id, self.gym, self.db)
        self.assertEqual(raised.exception.status_code, 409)

    def test_manual_retry_rejects_already_dispatched_call(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.db.commit()
        with self.assertRaises(HTTPException) as raised:
            retry_job(self.job.id, self.gym, self.db)
        self.assertEqual(raised.exception.status_code, 409)

    def test_completed_callback_marks_sent_and_duplicate_is_idempotent(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.job.tries = 1
        self.db.commit()
        first = self.callback("completed")
        second = self.callback("completed")
        self.db.refresh(self.job)
        self.assertEqual(first["status"], "SENT")
        self.assertTrue(second["duplicate"])
        self.assertEqual(self.job.status, "SENT")
        self.assertEqual(self.job.tries, 1)
        self.assertEqual(self.job.provider_status, "completed")

    def test_failed_busy_and_no_answer_callbacks_schedule_bounded_retries(self):
        for status in ("failed", "busy", "no-answer"):
            with self.subTest(status=status):
                self.job.status = "DISPATCHED"
                self.job.provider = "exotel:test-call-sid"
                self.job.tries = 0
                self.db.commit()
                result = self.callback(status)
                self.db.refresh(self.job)
                self.assertEqual(result["status"], "RETRYING")
                self.assertEqual(self.job.tries, 1)
                self.assertEqual(self.job.provider_status, status)
                self.assertGreater(self.job.run_at, app.now())

    def test_failed_callback_retry_limit_marks_job_failed(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.job.tries = 2
        self.db.commit()
        result = self.callback("busy")
        self.db.refresh(self.job)
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(self.job.tries, 2)

    def test_duplicate_failure_callback_does_not_add_retry(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.job.tries = 0
        self.db.commit()
        self.callback("no-answer")
        duplicate = self.callback("no-answer")
        self.db.refresh(self.job)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(self.job.tries, 1)
        self.assertEqual(self.job.status, "RETRYING")

    def test_unknown_call_sid_returns_not_found(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.db.commit()
        with patch.dict(os.environ, {"EXOTEL_WEBHOOK_SECRET": "test-webhook-secret"}, clear=False):
            token = app.exotel_callback_token(self.job.id)
            request = self.request(self.job.id, "unknown-sid", "completed", token=token)
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(extras.call_hook(request, self.db))
        self.assertEqual(raised.exception.status_code, 404)

    def test_invalid_callback_token_is_rejected(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.db.commit()
        request = self.request(self.job.id, "test-call-sid", "completed", token=f"{self.job.id}.1.invalid")
        with patch.dict(os.environ, {"EXOTEL_WEBHOOK_SECRET": "test-webhook-secret"}, clear=False):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(extras.call_hook(request, self.db))
        self.assertEqual(raised.exception.status_code, 403)

    def test_invalid_shared_webhook_secret_is_rejected(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.db.commit()
        request = self.request(self.job.id, "test-call-sid", "completed", legacy_secret="wrong-secret")
        with patch.dict(os.environ, {"EXOTEL_WEBHOOK_SECRET": "test-webhook-secret"}, clear=False):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(extras.call_hook(request, self.db))
        self.assertEqual(raised.exception.status_code, 403)

    def test_multipart_terminal_callback_payload_is_supported(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.db.commit()
        with patch.dict(os.environ, {"EXOTEL_WEBHOOK_SECRET": "test-webhook-secret"}, clear=False):
            token = app.exotel_callback_token(self.job.id)
            request = self.request(
                self.job.id,
                "test-call-sid",
                "completed",
                token=token,
                content_type="multipart/form-data",
            )
            result = asyncio.run(extras.call_hook(request, self.db))
        self.assertEqual(result["status"], "SENT")

    def test_legacy_secret_callback_remains_compatible_during_rollout(self):
        self.job.status = "DISPATCHED"
        self.job.provider = "exotel:test-call-sid"
        self.db.commit()
        request = self.request(self.job.id, "test-call-sid", "completed", legacy_secret="test-webhook-secret")
        with patch.dict(os.environ, {"EXOTEL_WEBHOOK_SECRET": "test-webhook-secret"}, clear=False):
            result = asyncio.run(extras.call_hook(request, self.db))
        self.assertEqual(result["status"], "SENT")

    def test_n8n_still_dispatches_whatsapp_jobs_only(self):
        self.job.kind = "WA"
        self.db.commit()
        response = Mock()
        with patch.dict(os.environ, self.credentials, clear=False), patch("extras.wa_cfg", return_value=None), patch("app._post", return_value=response) as post:
            self.run_worker()
        post.assert_called_once()
        self.db.refresh(self.job)
        self.assertEqual(self.job.status, "DISPATCHED")
        self.assertEqual(self.job.provider, "n8n")
        self.assertEqual(post.call_args.args[0], self.credentials["N8N_WEBHOOK_URL"])

    def test_n8n_callback_contract_is_preserved_for_whatsapp(self):
        self.job.kind = "WA"
        self.job.status = "DISPATCHED"
        self.job.provider = "n8n"
        self.db.commit()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/api/n8n/callback",
            "raw_path": b"/api/n8n/callback",
            "query_string": b"",
            "headers": [(b"x-gympilot-secret", b"test-n8n-secret")],
            "client": ("127.0.0.1", 12345),
            "server": ("gym.example.test", 443),
        }
        request = Request(scope)
        with patch.dict(os.environ, {"N8N_SECRET": "test-n8n-secret"}, clear=False):
            result = extras.n8n_cb(
                N8nJobCallback(job_id=self.job.id, status="SENT", provider_id="wa-message-id"),
                request,
                self.db,
            )
        self.db.refresh(self.job)
        self.assertTrue(result["ok"])
        self.assertEqual(self.job.status, "SENT")
        self.assertEqual(self.job.provider, "n8n:wa-message-id")


if __name__ == "__main__":
    unittest.main()
