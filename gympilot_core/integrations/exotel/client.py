"""Thin Exotel Voice v1 HTTP client. Never puts credentials in URLs, errors or logs."""
import requests

# Fixed allow-list: an owner can never point the server (and their auth header) at another host.
REGIONS = {"in": "api.in.exotel.com", "sg": "api.exotel.com"}


class ExotelError(Exception):
    """kind: auth | rejected | rate_limited | unreachable | unknown"""

    def __init__(self, message, kind="rejected"):
        super().__init__(message)
        self.kind = kind


def _base(region, sid):
    return f"https://{REGIONS[region]}/v1/Accounts/{sid}"


def check_account(region, sid, key, token):
    """Read-only request that proves SID, key, token and region belong together."""
    try:
        r = requests.get(f"{_base(region, sid)}/Calls.json", params={"PageSize": 1}, auth=(key, token), timeout=15)
    except requests.RequestException:
        raise ExotelError("Could not reach Exotel. Try again shortly.", "unreachable") from None
    if r.status_code in (401, 403):
        raise ExotelError("Exotel rejected the API key or token for this account SID and region.", "auth")
    if r.status_code == 404:
        raise ExotelError("Account SID not found in this region.", "auth")
    if r.status_code >= 300:
        raise ExotelError(f"Exotel returned HTTP {r.status_code}.", "unreachable")


def connect_to_flow(region, sid, key, token, data):
    """Ring data['From'] and connect them to the gym's flow. Returns (call_sid, status)."""
    try:
        r = requests.post(f"{_base(region, sid)}/Calls/connect.json", auth=(key, token), data=data, timeout=20)
    except requests.ConnectTimeout:  # never connected, so nothing was dialled
        raise ExotelError("Could not connect to Exotel", "unreachable") from None
    except requests.RequestException:
        raise ExotelError("Exotel request outcome is unknown", "unknown") from None
    code = r.status_code
    if code in (401, 403):
        raise ExotelError("Exotel rejected the gym's API credentials", "auth")
    if code == 429:
        raise ExotelError("Exotel rate limit reached", "rate_limited")
    if code >= 500 or code == 408:
        raise ExotelError(f"Exotel returned HTTP {code}; outcome unknown", "unknown")
    if code >= 400:
        raise ExotelError(f"Exotel API returned HTTP {code}", "rejected")
    try:
        call = r.json()["Call"]
        call_sid = str(call["Sid"]).strip()
        status = str(call.get("Status") or "in-progress").strip().lower()
    except (AttributeError, KeyError, TypeError, ValueError):
        call_sid = ""
    if not call_sid or len(call_sid) > 128:
        raise ExotelError("Exotel response did not contain a valid call SID", "unknown")
    return call_sid, status
