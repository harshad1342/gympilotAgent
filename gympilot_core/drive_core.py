"""Google Drive reporting logic without database or web imports (unit tested)."""
import base64, datetime as dt, hashlib, hmac, io, json, re, time
from zoneinfo import ZoneInfo
import requests
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SHEETS = {
    "Attendance": "Attendance ID|Member ID|Member Name|Mobile Number|Membership ID|Membership Type|Attendance Date|Check-in Time|Check-out Time|Attendance Status|Gym Name|Created At",
    "New Members": "Member ID|Member Name|Mobile Number|Email|Gender|Registration Date|Membership Type|Membership Start Date|Membership Expiry Date|Registration Source|Preferred Language|Gym Name|Created At",
    "Membership Expiring": "Member ID|Member Name|Mobile Number|Membership ID|Membership Type|Membership Start Date|Membership Expiry Date|Days Remaining|Membership Status|Renewal Status|Gym Name",
    "Calls": "Call Log ID|Member ID|Member Name|Mobile Number|Event Type|Calling Language|Voice Template|Provider Call ID|Call Status|Call Duration|Initiated At|Completed At|Error Message",
    "WhatsApp": "Notification Log ID|Member ID|Member Name|Mobile Number|Event Type|Language|Message Template|Provider Message ID|Delivery Status|Sent At|Delivered At|Error Message",
}

class DriveError(Exception):
    def __init__(self, message, permanent=False, reconnect=False):
        super().__init__(message)
        self.permanent, self.reconnect = permanent, reconnect

def safe(v):
    return "'" + v if isinstance(v, str) and v.lstrip()[:1] in ("=", "+", "-", "@") else v

def build_workbook(rows):
    book = Workbook()
    book.remove(book.active)
    for title, header in SHEETS.items():
        ws = book.create_sheet(title)
        ws.append(header.split("|"))
        for r, row in enumerate(rows.get(title, []), 2):
            ws.append([safe(v) for v in row])
            for c in ws[r]:
                if isinstance(c.value, dt.datetime): c.number_format = "yyyy-mm-dd hh:mm"
                elif isinstance(c.value, dt.date): c.number_format = "yyyy-mm-dd"
                if r % 2: c.fill = PatternFill("solid", fgColor="F2F4F7")
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="126B62")
            ws.column_dimensions[c.column_letter].width = max(16, len(c.value) + 4)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()

def folder_name(name):
    return re.sub(r"[^\w\-]+", "_", name, flags=re.UNICODE).strip("_")[:60] or "Gym"

def bounds(day, tz):
    """Naive-UTC start and end of a gym-local calendar day."""
    start = dt.datetime.combine(day, dt.time.min, ZoneInfo(tz))
    to_utc = lambda d: d.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return to_utc(start), to_utc(start + dt.timedelta(days=1))

def due_dates(now_utc, tz, report_time, connected_utc):
    """[(date, cutoff_utc)]: a report is current if it completed at or after the cutoff.

    Yesterday is finalised after midnight (catches late records and downtime);
    today is produced from report_time.
    """
    zone = ZoneInfo(tz)
    local = now_utc.replace(tzinfo=dt.timezone.utc).astimezone(zone)
    first = connected_utc.replace(tzinfo=dt.timezone.utc).astimezone(zone).date()
    today, out = local.date(), []
    yesterday = today - dt.timedelta(days=1)
    if yesterday >= first:
        out.append((yesterday, bounds(yesterday, tz)[1]))
    at = dt.datetime.combine(today, dt.time.fromisoformat(report_time), zone)
    if local >= at:
        out.append((today, at.astimezone(dt.timezone.utc).replace(tzinfo=None)))
    return out

def make_state(secret, gym_id, nonce, ttl=600):
    body = f"{gym_id}.{int(time.time()) + ttl}.{nonce}"
    return body + "." + hmac.new(secret.encode(), ("drive:" + body).encode(), hashlib.sha256).hexdigest()

def read_state(secret, state):
    try:
        body, sig = state.rsplit(".", 1)
        gym_id, exp, nonce = body.split(".")
        good = hmac.new(secret.encode(), ("drive:" + body).encode(), hashlib.sha256).hexdigest()
        assert hmac.compare_digest(sig, good) and int(exp) > time.time()
        return int(gym_id), nonce
    except (ValueError, AssertionError, AttributeError):
        raise DriveError("Invalid or expired sign-in request. Start again.", permanent=True)

def check(response):
    if response.status_code < 300:
        return response
    code, text = response.status_code, response.text
    if code == 401 or "invalid_grant" in text:
        raise DriveError("Google access was revoked. Reconnect Google Drive.", True, True)
    temporary = code == 429 or code >= 500 or "ateLimitExceeded" in text
    raise DriveError(f"Google API returned HTTP {code}", permanent=not temporary)

class Drive:
    def __init__(self, access_token, http=requests):
        self.http, self.h = http, {"Authorization": "Bearer " + access_token}

    def call(self, method, url, **kw):
        headers = {**self.h, **kw.pop("headers", {})}
        try:
            return self.http.request(method, url, headers=headers, timeout=30, **kw)
        except requests.RequestException:
            raise DriveError("Google Drive is unreachable")

    def get(self, file_id):
        """Metadata, or None when the item was deleted or trashed."""
        r = self.call("GET", f"{FILES}/{file_id}", params={"fields": "id,trashed,webViewLink"})
        if r.status_code == 404:
            return None
        data = check(r).json()
        return None if data.get("trashed") else data

    def find(self, key):
        q = f"appProperties has {{ key='gp' and value='{key}' }} and trashed=false"
        found = check(self.call("GET", FILES, params={"q": q, "fields": "files(id,webViewLink)"})).json()
        return (found.get("files") or [None])[0]

    def ensure_folder(self, key, name, parent, known_id=None):
        item = (known_id and self.get(known_id)) or self.find(key)
        if item:
            return item["id"]
        body = {"name": name, "mimeType": FOLDER, "appProperties": {"gp": key}}
        if parent:
            body["parents"] = [parent]
        return check(self.call("POST", FILES, json=body, params={"fields": "id"})).json()["id"]

    def put_file(self, key, name, parent, content, known_id=None):
        """Create or overwrite one workbook; never adds a second copy."""
        item = (known_id and self.get(known_id)) or self.find(key)
        fields = {"fields": "id,webViewLink"}
        if item:
            return check(self.call("PATCH", f"{UPLOAD}/{item['id']}", params={"uploadType": "media", **fields},
                                   data=content, headers={"Content-Type": XLSX})).json()
        meta = json.dumps({"name": name, "parents": [parent], "appProperties": {"gp": key}})
        boundary = "gp" + hashlib.sha256(content).hexdigest()[:24]
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                f"--{boundary}\r\nContent-Type: {XLSX}\r\n\r\n").encode() + content + f"\r\n--{boundary}--".encode()
        return check(self.call("POST", UPLOAD, params={"uploadType": "multipart", **fields}, data=body,
                               headers={"Content-Type": f"multipart/related; boundary={boundary}"})).json()
    def upload_new(self, key, name, parent, content, mime):
        """Create a new file every time (used for profile photos, so earlier photos stay in Drive)."""
        meta = json.dumps({"name": name, "parents": [parent], "appProperties": {"gp": key}})
        boundary = "gp" + hashlib.sha256(content + key.encode()).hexdigest()[:24]
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n").encode() + content + f"\r\n--{boundary}--".encode()
        return check(self.call("POST", UPLOAD, params={"uploadType": "multipart", "fields": "id,webViewLink"}, data=body,
                               headers={"Content-Type": f"multipart/related; boundary={boundary}"})).json()


SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
SHEET_TABS = {
    "Attendance": "Date|Check-in Time|Member ID|Member Name|Mobile Number|Member Code|Plan",
    "New Members": "Join Date|Member ID|Member Name|Mobile Number|Plan|Amount|Expiry",
    "Expired": "Member ID|Member Name|Mobile Number|Plan|Expiry|Days Overdue",
    "Expiring": "Member ID|Member Name|Mobile Number|Plan|Expiry|Days Left",
    "Personal Training": "Member ID|Member Name|Mobile Number|Plan|Expiry",
    "Payments": "Date|Member ID|Member Name|Amount|Method",
    "Inactive Members": "Member ID|Member Name|Mobile Number|Last Visit|Days Absent",
}

def cell(v):
    v = v.isoformat(sep=" ", timespec="minutes") if isinstance(v, dt.datetime) else str(v) if isinstance(v, dt.date) else v
    return safe("" if v is None else v)

def _sheet_methods():
    def ensure_spreadsheet(self, key, name, parent, known_id=None):
        item = (known_id and self.get(known_id)) or self.find(key)
        if item:
            return item
        body = {"name": name, "mimeType": "application/vnd.google-apps.spreadsheet", "parents": [parent], "appProperties": {"gp": key}}
        item = check(self.call("POST", FILES, json=body, params={"fields": "id,webViewLink"})).json()
        tabs = list(SHEET_TABS)
        reqs = [{"updateSheetProperties": {"properties": {"sheetId": 0, "title": tabs[0]}, "fields": "title"}}]
        reqs += [{"addSheet": {"properties": {"title": t}}} for t in tabs[1:]]
        check(self.call("POST", f"{SHEETS_API}/{item['id']}:batchUpdate", json={"requests": reqs}))
        return item

    def write_tab(self, sheet_id, tab, rows):
        """Replace a tab with its header plus these rows (used by the daily rebuild)."""
        base = f"{SHEETS_API}/{sheet_id}/values/" + tab.replace(" ", "%20")
        check(self.call("POST", base + ":clear", json={}))
        values = [SHEET_TABS[tab].split("|")] + [[cell(v) for v in r] for r in rows]
        check(self.call("PUT", base + "!A1", params={"valueInputOption": "RAW"}, json={"values": values}))

    def append_row(self, sheet_id, tab, row):
        url = f"{SHEETS_API}/{sheet_id}/values/" + tab.replace(" ", "%20") + "!A1:append"
        check(self.call("POST", url, params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                        json={"values": [[cell(v) for v in row]]}))

    Drive.ensure_spreadsheet, Drive.write_tab, Drive.append_row = ensure_spreadsheet, write_tab, append_row

_sheet_methods()
