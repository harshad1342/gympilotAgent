"""Razorpay Standard Checkout for gym subscriptions. Razorpay is mocked; signatures are real HMACs."""
import asyncio
import datetime as dt
import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

import app
import extras
from gympilot_core.database import Base
from gympilot_core.models import GymSub, Gym, Notif, SubPlan, SubscriptionPayment, User
from gympilot_core.schemas import SubscriptionCheckout

ENV = {"RAZORPAY_KEY_ID": "rzp_test_key", "RAZORPAY_KEY_SECRET": "key-secret", "RAZORPAY_WEBHOOK_SECRET": "hook-secret"}
sign = lambda secret, text: hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()


class PaymentTests(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.db = sessionmaker(engine, expire_on_commit=False)()
        self.addCleanup(self.db.close)
        self.a, self.b = Gym(name="A", public_id="A"), Gym(name="B", public_id="B")
        self.db.add_all([self.a, self.b])
        self.plan = SubPlan(name="Growth", price=999, member_limit=0, billing_cycle="monthly")
        self.yearly = SubPlan(name="Turbo 365", price=9990, member_limit=0, billing_cycle="yearly")
        self.db.add_all([self.plan, self.yearly])
        self.db.flush()
        self.user = User(id=9, email="o@x.test", pw="x", role="OWNER", gym_id=self.a.id)
        self.db.commit()

    def order(self, gym=None, cycle=None, rzp_id="order_1", plan=None):
        resp = Mock(status_code=200)
        resp.json.return_value = {"id": rzp_id}
        with patch("extras.requests.request", return_value=resp) as call:
            data = extras.subscription_checkout(SubscriptionCheckout(plan_id=(plan or self.plan).id, billing_cycle=cycle),
                                                gym or self.a, self.user, self.db)
        return data, call

    def confirm(self, gym, order_id="order_1", pay_id="pay_1", status="captured", amount=99900, sig=None):
        body = extras.PaymentConfirm(razorpay_order_id=order_id, razorpay_payment_id=pay_id,
                                     razorpay_signature=sig or sign("key-secret", f"{order_id}|{pay_id}"))
        info = Mock(status_code=200)
        info.json.return_value = {"id": pay_id, "order_id": order_id, "status": status, "amount": amount}
        with patch("extras.requests.request", return_value=info):
            return extras.subscription_verify(body, gym, self.db)

    def webhook(self, event, order_id="order_1", amount=99900, secret="hook-secret", pay_id="pay_1"):
        body = json.dumps({"event": event, "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": amount}}}}).encode()
        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}
        req = Request({"type": "http", "method": "POST", "path": "/", "query_string": b"",
                       "headers": [(b"x-razorpay-signature", sign(secret, body.decode()).encode())]}, receive)
        return asyncio.run(extras.rzp(req, self.db))

    def ends(self):
        self.db.expire_all()
        return extras.sub_of(self.db, self.a.id).ends

    def grant(self, days):
        """A paid subscription (plan set) ending `days` from today."""
        extras.activate(self.db, self.a.id, self.plan.id, 1)
        extras.sub_of(self.db, self.a.id).ends = app.today() + dt.timedelta(days=days)
        self.db.commit()

    def test_checkout_creates_an_order_for_the_server_side_price(self):
        data, call = self.order()
        self.assertEqual((data["amount"], data["order_id"], data["key_id"]), (99900, "order_1", "rzp_test_key"))
        self.assertEqual(call.call_args.kwargs["json"]["amount"], 99900)
        self.assertNotIn("key-secret", json.dumps(data))
        pay = self.db.scalar(select(SubscriptionPayment))
        self.assertEqual((pay.status, pay.gateway_order_id), ("PENDING", "order_1"))

    def test_yearly_plan_charges_its_own_price_for_12_months_without_asking_a_cycle(self):
        data, call = self.order(plan=self.yearly)   # no billing_cycle given: the plan decides
        self.assertEqual(data["amount"], 999000)
        self.assertIn("(yearly)", data["description"])
        pay = self.db.scalar(select(SubscriptionPayment))
        self.assertEqual((pay.billing_cycle, pay.months, pay.amount_paise), ("yearly", 12, 999000))
        before = self.ends()
        self.confirm(self.a, amount=999000)
        self.assertEqual(self.ends(), app.add_months(max(before, app.today()), 12))

    def test_cycle_that_contradicts_the_plan_is_refused_and_gateway_off_is_503(self):
        with self.assertRaises(HTTPException) as err:
            self.order(plan=self.yearly, cycle="monthly")
        self.assertEqual(err.exception.status_code, 400)
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": ""}), self.assertRaises(HTTPException) as err:
            self.order()
        self.assertEqual(err.exception.status_code, 503)

    def test_valid_signature_and_captured_payment_extends_plan_once(self):
        self.order()
        before = self.ends()
        self.assertEqual(self.confirm(self.a)["status"], "PAID")
        self.assertEqual(self.confirm(self.a)["status"], "PAID")
        self.assertEqual(self.webhook("payment.captured")["ok"], True)
        self.assertGreater(self.ends(), before)
        self.assertEqual(self.ends(), app.add_months(max(before, app.today()), 1))   # exactly one month, applied once
        self.assertEqual(self.db.scalar(select(SubscriptionPayment.status)), "PAID")

    def test_webhook_alone_activates_and_duplicates_are_harmless(self):
        self.order()
        self.webhook("payment.captured")
        first = self.ends()
        self.webhook("payment.captured")
        self.webhook("order.paid")
        self.assertEqual(self.ends(), first)

    def test_bad_signature_is_rejected(self):
        self.order()
        with self.assertRaises(HTTPException) as err:
            self.confirm(self.a, sig="0" * 64)
        self.assertEqual(err.exception.status_code, 400)
        self.assertEqual(self.db.scalar(select(SubscriptionPayment.status)), "PENDING")

    def test_another_gym_cannot_confirm_this_order(self):
        self.order()
        with self.assertRaises(HTTPException) as err:
            self.confirm(self.b)
        self.assertEqual(err.exception.status_code, 404)

    def test_wrong_amount_never_activates(self):
        self.order()
        self.webhook("payment.captured", amount=100)
        self.assertEqual(self.db.scalar(select(SubscriptionPayment.status)), "PENDING")
        self.assertEqual(self.confirm(self.a, amount=100)["status"], "REVIEW")

    def test_authorized_but_uncaptured_stays_pending_and_failed_attempt_keeps_order_payable(self):
        self.order()
        self.assertEqual(self.confirm(self.a, status="authorized")["status"], "PENDING")
        self.webhook("payment.failed")
        self.assertEqual(self.db.scalar(select(SubscriptionPayment.status)), "PENDING")
        self.assertEqual(self.confirm(self.a, pay_id="pay_2")["status"], "PAID")

    def test_unsigned_webhook_is_rejected(self):
        self.order()
        with self.assertRaises(HTTPException):
            self.webhook("payment.captured", secret="wrong")

    def test_expiry_reminders_once_per_threshold(self):
        self.grant(3)
        for _ in range(3):
            extras.subscription_reminders(self.db, self.a)
        texts = list(self.db.scalars(select(Notif.text).where(Notif.gym_id == self.a.id)))
        self.assertEqual(len(texts), 1)
        self.assertIn("in 3 days", texts[0])
        self.grant(20)
        extras.subscription_reminders(self.db, self.a)
        self.assertEqual(len(list(self.db.scalars(select(Notif.id)))), 1)


if __name__ == "__main__":
    unittest.main()
