# Razorpay setup (GymPilot subscriptions only)

Gym owners pay with Razorpay Standard Checkout: GymPilot creates an order on the server, the browser opens Razorpay's payment window, and the plan is activated only after the payment is verified.

1. In the Razorpay dashboard create API keys. Set `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` on the web service.
2. Under Settings > Payment Methods, enable what you want to offer: UPI (Google Pay, PhonePe, Paytm and other apps), cards, netbanking, wallets. **The window shows only the methods enabled on your account**, and some need Razorpay's approval.
3. Add a webhook to `https://<domain>/api/razorpay/webhook` with events `payment.captured`, `order.paid`, `payment.failed` (the older `payment_link.paid` and `payment_link.cancelled` are still handled for links created before this version). Put its secret in `RAZORPAY_WEBHOOK_SECRET`.
4. Keep payment capture on automatic. A payment that is authorized but not captured does not activate the plan.
5. Test with Razorpay test keys and its test UPI and card details before using live keys.

**How activation is protected**
- The price comes from the server, never from the browser.
- The browser result is checked against Razorpay's signature, then against Razorpay's own record of the payment (order, status, amount).
- The signed webhook does the same, so a closed browser tab still activates the plan. Whichever arrives first wins; the other is ignored.
- A payment of the wrong amount never activates and is written to the audit log.

**Expiry reminders:** owners see a banner on every page from 7 days before the plan ends (red from 3 days), and get an in-app alert at 7, 3, 1 and 0 days. An expired gym is locked to the Billing page until it pays; data is kept.

Monthly and yearly terms are supported. Quarterly is not implemented. Renewals are manual, not automatic recurring debits. Exotel charges are never billed through GymPilot.
