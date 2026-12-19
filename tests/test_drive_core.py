import datetime as dt, io, importlib.util, unittest
from pathlib import Path
from openpyxl import load_workbook

# loaded by path so these tests need no database or web stack
spec = importlib.util.spec_from_file_location("drive_core", Path(__file__).parents[1] / "gympilot_core" / "drive_core.py")
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)

class Resp:
    def __init__(self, data=None, code=200):
        self.status_code, self.data, self.text = code, data or {}, str(data)
    def json(self):
        return self.data

class FakeDrive:
    def __init__(self):
        self.items, self.n = {}, 0
    def request(self, method, url, params=None, json=None, data=None, **kw):
        if method == "GET" and url == core.FILES:
            key = params["q"].split("value='")[1].split("'")[0]
            return Resp({"files": [{"id": i} for i, k in self.items.items() if k == key]})
        if method == "GET":
            i = url.rsplit("/", 1)[1]
            return Resp({"id": i}) if i in self.items else Resp(code=404)
        if method == "PATCH":
            return Resp({"id": url.rsplit("/", 1)[1]})
        self.n += 1
        key = json["appProperties"]["gp"] if json else data.decode("latin1").split('"gp": "')[1].split('"')[0]
        self.items[f"id{self.n}"] = key
        return Resp({"id": f"id{self.n}"})

class DriveCoreTests(unittest.TestCase):
    def test_sheets_headers_and_formula_safety(self):
        book = load_workbook(io.BytesIO(core.build_workbook({"Attendance": [[1, 2, "=HACK()"]]})))
        self.assertEqual(book.sheetnames, ["Attendance", "New Members", "Membership Expiring", "Calls", "WhatsApp"])
        self.assertEqual(book["Calls"]["A1"].value, "Call Log ID")
        self.assertEqual(book["Attendance"]["C2"].value, "'=HACK()")
        self.assertEqual(book["Attendance"].freeze_panes, "A2")

    def test_reruns_and_lost_ids_never_duplicate(self):
        fake = FakeDrive()
        d = core.Drive("t", fake)
        folder = d.ensure_folder("g1:gym", "A", None)
        self.assertEqual(d.ensure_folder("g1:gym", "A", None), folder)
        first = d.put_file("g1:f", "a.xlsx", folder, b"x")["id"]
        self.assertEqual(d.put_file("g1:f", "a.xlsx", folder, b"y", first)["id"], first)
        self.assertEqual(d.put_file("g1:f", "a.xlsx", folder, b"z")["id"], first)
        self.assertNotEqual(d.ensure_folder("g2:gym", "A", None), folder)
        self.assertEqual(len(fake.items), 3)

    def test_timezones_and_late_finalisation(self):
        now = dt.datetime(2026, 12, 13, 18, 45)  # 00:15 on the 14th in India, 13th in London
        old = dt.datetime(2026, 12, 1)
        self.assertEqual([d for d, _ in core.due_dates(now, "Asia/Kolkata", "23:59", old)], [dt.date(2026, 12, 13)])
        self.assertEqual([d for d, _ in core.due_dates(now, "Europe/London", "18:00", old)],
                         [dt.date(2026, 12, 12), dt.date(2026, 12, 13)])

    def test_state_and_error_classes(self):
        state = core.make_state("s", 7, "n")
        self.assertEqual(core.read_state("s", state), (7, "n"))
        for bad in (state + "0", core.make_state("s", 7, "n", ttl=-1)):
            self.assertRaises(core.DriveError, core.read_state, "s", bad)
        for code, permanent in ((500, False), (429, False), (400, True)):
            with self.assertRaises(core.DriveError) as caught:
                core.check(Resp(code=code))
            self.assertEqual(caught.exception.permanent, permanent)

class SheetTests(unittest.TestCase):
    def test_spreadsheet_is_created_once_with_all_tabs(self):
        class Fake(FakeDrive):
            def request(self, method, url, **kw):
                self.calls = getattr(self, "calls", []) + [url]
                if "batchUpdate" in url:
                    return Resp({})
                return super().request(method, url, **kw)
        fake = Fake()
        d = core.Drive("t", fake)
        first = d.ensure_spreadsheet("g1:sheet", "n", "folder")["id"]
        self.assertEqual(d.ensure_spreadsheet("g1:sheet", "n", "folder")["id"], first)
        self.assertEqual(sum("batchUpdate" in u for u in fake.calls), 1)
        self.assertEqual(list(core.SHEET_TABS)[:3], ["Attendance", "New Members", "Expired"])

    def test_cells_are_strings_and_formula_safe(self):
        self.assertEqual(core.cell(dt.date(2026, 12, 1)), "2026-12-01")
        self.assertEqual(core.cell("=SUM(A1)"), "'=SUM(A1)")
        self.assertEqual(core.cell(None), "")

if __name__ == "__main__":
    unittest.main()
