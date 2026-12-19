# Local development vs deployment

| | Local (`APP_ENV=local`, or opened on localhost / a Wi-Fi address) | Deployed (`APP_ENV=production`) |
|---|---|---|
| Plan payment | **Simulated.** "Pay" opens a test dialog (success / failure). No money moves, Razorpay is never called, even if keys are in `.env`. | Real Razorpay checkout (needs `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, webhook secret). |
| QR check-in link | This computer's Wi-Fi address, e.g. `http://192.168.1.20:8000/scan/...` | `PUBLIC_URL`, e.g. `https://gym.example.com/scan/...` |
| Tunnel (ngrok) | Not needed | Not needed |

If `APP_ENV` is empty, GymPilot decides per request: localhost / private address = local, a public domain = production. A live site can therefore never fall into simulated payments by accident. Set `APP_ENV=production` explicitly on the server anyway (render.yaml already does).

## Run
```
uvicorn app:app --reload --host 0.0.0.0
```
Open http://127.0.0.1:8000. Phones on the same Wi-Fi can scan the gym QR (allow Python through the firewall when asked). Phone and computer must be on the same network.

## What still needs a public HTTPS address
Only things that are called *by* another service: Exotel call-result callbacks, WhatsApp delivery webhooks, Razorpay webhooks, Google OAuth redirect on a non-localhost domain. For those, either deploy, or run a tunnel temporarily and set `PUBLIC_URL`. Plain QR check-in, plans (simulated), members, reports and WhatsApp *sending* work without a tunnel.

## `.env` tips
* A Google service-account key must not be pasted across many lines. Run `python scripts/fix_env.py`, or save the key as `secrets/google-service-account.json` and set `GOOGLE_SERVICE_ACCOUNT_FILE=secrets/google-service-account.json`. (GymPilot also repairs a pasted multi-line key by itself when it loads `.env`.)
* Exotel and WhatsApp details are entered per gym inside the app (Calling and Automations pages), not in `.env`.
* Never commit `.env` or `secrets/`, and never share them in chat or e-mail. Rotate any key that was shared.
