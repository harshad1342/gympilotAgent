"""Where is GymPilot running? Local development or a real deployment.

APP_ENV=local       payments are simulated (no real money), links use this machine's address
APP_ENV=production  real Razorpay payments, links use PUBLIC_URL
APP_ENV unset       decided per request: a localhost / private-network address is local, any public domain is production
                    (so a forgotten setting can never turn a live site into a free-plans site)
"""
import io
import os
import socket
from ipaddress import ip_address
from urllib.parse import urlsplit

LOCAL = {"local", "dev", "development", "test"}
PRODUCTION = {"prod", "production", "live"}


def explicit_env():
    value = os.getenv("APP_ENV", "").strip().lower()
    return "local" if value in LOCAL else "production" if value in PRODUCTION else ""


def private_host(host):
    host = (host or "").split(":")[0].strip("[]").lower()
    if host in ("localhost", ""):
        return True
    try:
        address = ip_address(host)
        return address.is_private or address.is_loopback
    except ValueError:
        return host.endswith(".local")


def is_local(request=None):
    explicit = explicit_env()
    if explicit:
        return explicit == "local"
    if request is None:
        return False
    return private_host(request.headers.get("host") or urlsplit(str(request.base_url)).netloc)


def lan_ip():
    """This computer's address on the local network (what a phone on the same Wi-Fi must open)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))   # no packet is sent
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def local_origin(request):
    parts = urlsplit(str(request.base_url))
    host = parts.hostname or "localhost"
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        host = lan_ip()
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


def site_url(request):
    """Base address for QR codes and links: this machine in local mode, PUBLIC_URL when deployed."""
    if is_local(request):
        return local_origin(request).rstrip("/")
    return (os.getenv("PUBLIC_URL") or str(request.base_url)).rstrip("/")


def mail_base_url():
    """Base address for links in e-mails (no request available)."""
    if explicit_env() == "local" or (not explicit_env() and not os.getenv("PUBLIC_URL")):
        return f"http://{lan_ip()}:{os.getenv('PORT', '8000')}"
    return os.getenv("PUBLIC_URL", "").rstrip("/")


def load_env_file(path=".env"):
    """Load .env like python-dotenv, but also accept a pasted multi-line JSON value (e.g. a Google service-account key).

    A value that starts with { and spans several lines is joined into one line first, so no line is dropped
    and no 'could not parse statement' warnings appear.
    """
    from dotenv import load_dotenv
    if not os.path.exists(path):
        return False
    out, lines, i = [], open(path, encoding="utf-8-sig").read().splitlines(), 0
    while i < len(lines):
        line = lines[i]
        key, _, rest = line.partition("=")
        if _ and not line.lstrip().startswith("#") and rest.strip().startswith("{") and rest.count("{") > rest.count("}"):
            block, depth = [rest.strip()], rest.count("{") - rest.count("}")
            while depth > 0 and i + 1 < len(lines):
                i += 1
                block.append(lines[i].strip())
                depth += lines[i].count("{") - lines[i].count("}")
            out.append(f"{key.strip()}='{''.join(block)}'")
        else:
            out.append(line)
        i += 1
    return load_dotenv(stream=io.StringIO("\n".join(out)))
