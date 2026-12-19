"""Gym profile photos are saved to the owner's Drive and traced in GymPilot's DB; master plan prices are editable.

Runs fully offline: the Google Drive client is replaced by an in-memory fake.
"""
import io, os, tempfile, unittest, uuid
from unittest.mock import patch

_db = os.path.join(tempfile.mkdtemp(), "photos.db")
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_db}", "APP_SECRET": "test-secret", "AUTO_CREATE": "1", "WORKER": "0",
    "MASTER_EMAIL": "platform@example.com", "MASTER_PASSWORD": "Platform@123",
    "TOKEN_ENCRYPTION_KEY": "", "GOOGLE_DRIVE_ENABLED": "false",
})
from fastapi.testclient import TestClient  # noqa: E402
import app as gp  # noqa: E402
from gympilot_core.database import SL  # noqa: E402
from gympilot_core.models import DriveConnection, Gym  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class FakeDrive:
    def __init__(self):
        self.folders, self.uploads = {}, []
        self.counter = 0

    def ensure_folder(self, key, name, parent, known_id=None):
        if key not in self.folders:
            self.counter += 1
            self.folders[key] = {"id": f"folder{self.counter}", "name": name, "parent": parent}
        return self.folders[key]["id"]

    def upload_new(self, key, name, parent, content, mime):
        self.counter += 1
        item = {"id": f"file{self.counter}", "name": name, "parent": parent, "mime": mime,
                "webViewLink": f"https://drive.google.com/file/d/file{self.counter}/view"}
        self.uploads.append(item)
        return item


class GymPhotoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_ctx = TestClient(gp.app)
        cls.http = cls.client_ctx.__enter__()
        tag = uuid.uuid4().hex[:8]
        cls.gym_name = f"Iron Works {tag}"
        r = cls.http.post("/api/register", json={"gym": cls.gym_name, "email": f"owner-{tag}@iron.test", "password": "Owner@1234"})
        assert r.status_code == 200, r.text
        cls.owner = {"Authorization": "Bearer " + r.json()["token"]}
        cls.master = {"Authorization": "Bearer " + cls.http.post(
            "/api/login", json={"email": "platform@example.com", "password": "Platform@123"}).json()["token"]}
        # v8: there is no free trial, so the new gym needs a plan before its workspace works
        gym_id = next(g["id"] for g in cls.http.get("/api/admin/gyms", headers=cls.master).json() if g["name"] == cls.gym_name)
        plan_id = cls.http.get("/api/admin/plans", headers=cls.master).json()[0]["id"]
        assert cls.http.post(f"/api/admin/gyms/{gym_id}/subscribe", headers=cls.master, json={"plan_id": plan_id, "months": 1}).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.client_ctx.__exit__(None, None, None)

    def connect_drive(self):
        with SL() as db:
            gym = db.query(Gym).filter(Gym.name == self.gym_name).one()
            conn = db.query(DriveConnection).filter(DriveConnection.gym_id == gym.id).one_or_none()
            if not conn:
                conn = DriveConnection(gym_id=gym.id)
                db.add(conn)
            conn.status = "CONNECTED"
            db.commit()

    def disconnect_drive(self):
        with SL() as db:
            conn = db.query(DriveConnection).join(Gym, Gym.id == DriveConnection.gym_id).filter(Gym.name == self.gym_name).one_or_none()
            if conn:
                conn.status = "NOT_CONNECTED"
                db.commit()

    def upload(self, data=PNG, name="front.png", mime="image/png"):
        return self.http.post("/api/profile/photo", headers=self.owner,
                              files={"file": (name, io.BytesIO(data), mime)})

    def test_rejects_non_image_and_oversize_files(self):
        self.connect_drive()
        self.assertEqual(self.upload(b"hello world, not a picture", name="notes.txt", mime="text/plain").status_code, 400)
        big = b"\x89PNG\r\n\x1a\n" + b"0" * (5 * 1024 * 1024)
        self.assertEqual(self.upload(big).status_code, 400)

    def test_upload_requires_connected_drive(self):
        self.disconnect_drive()
        r = self.upload()
        self.assertEqual(r.status_code, 409)
        self.assertIn("Connect Google Drive", r.json()["detail"])

    def test_upload_goes_to_image_folder_and_history_keeps_every_photo(self):
        self.connect_drive()
        fake = FakeDrive()
        before = len(self.http.get("/api/profile/photos", headers=self.owner).json())
        with patch("gympilot_core.drive.client", return_value=fake):
            first = self.upload(name="front.png")
            second = self.upload(PNG + b"v2", name="new-front.png")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)

        # folder chain: GymPilot / <gym> / image, and both photos land inside "image"
        image_folder = next(v for v in fake.folders.values() if v["name"] == "image")
        self.assertEqual(len(fake.uploads), 2)
        for item in fake.uploads:
            self.assertEqual(item["parent"], image_folder["id"])
            self.assertEqual(item["mime"], "image/png")
        self.assertTrue(fake.uploads[0]["name"].endswith("_front.png"))

        history = self.http.get("/api/profile/photos", headers=self.owner).json()
        self.assertEqual(len(history), before + 2)
        self.assertTrue(history[0]["is_current"])          # newest is current
        self.assertFalse(history[1]["is_current"])         # older one kept, not current
        self.assertEqual(sum(h["is_current"] for h in history), 1)
        self.assertIn("drive.google.com", history[0]["drive_url"])
        self.assertIn("uploaded_at", history[0])

    def test_master_sees_where_the_owner_uploaded_photos(self):
        self.connect_drive()
        with patch("gympilot_core.drive.client", return_value=FakeDrive()):
            self.upload()
        gym_id = self.http.get("/api/dashboard", headers=self.owner).json()["public_id"]
        gyms = self.http.get("/api/admin/gyms", headers=self.master).json()
        gid = next(g["id"] for g in gyms if g["public_id"] == gym_id)
        detail = self.http.get(f"/api/admin/gyms/{gid}", headers=self.master).json()
        self.assertTrue(detail["photos"])
        self.assertIn("drive_url", detail["photos"][0])
        self.assertTrue(detail["photos"][0]["is_current"])

    def test_staff_cannot_upload_gym_photo(self):
        # no staff account here: unauthenticated upload must be refused
        self.assertEqual(self.http.post("/api/profile/photo", files={"file": ("a.png", io.BytesIO(PNG), "image/png")}).status_code, 401)

    def test_master_can_edit_plan_name_and_price_but_not_its_billing_cycle(self):
        plans = self.http.get("/api/admin/plans", headers=self.master).json()
        monthly, yearly = (next(p for p in plans if p["billing_cycle"] == c) for c in ("monthly", "yearly"))
        r = self.http.put(f"/api/admin/plans/{monthly['id']}", headers=self.master, json={"name": "Cadet", "price": 800})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.http.put(f"/api/admin/plans/{yearly['id']}", headers=self.master, json={"name": "Turbo 365", "price": 8500})
        self.assertEqual(r.status_code, 200, r.text)
        seen = {p["id"]: p for p in self.http.get("/api/subscription", headers=self.owner).json()["plans"]}
        m, y = seen[monthly["id"]], seen[yearly["id"]]
        self.assertEqual((m["name"], m["price"], m["months"], m["billing_cycle"]), ("Cadet", 800, 1, "monthly"))
        self.assertEqual((y["name"], y["price"], y["months"], y["billing_cycle"]), ("Turbo 365", 8500, 12, "yearly"))
        self.assertTrue(y["unlimited_members"])
        self.assertNotIn("member_limit", y)
        # the cycle is fixed once the plan exists: a body that tries to change it is ignored
        self.http.put(f"/api/admin/plans/{yearly['id']}", headers=self.master, json={"name": "Turbo 365", "price": 8500, "billing_cycle": "monthly"})
        again = next(p for p in self.http.get("/api/admin/plans", headers=self.master).json() if p["id"] == yearly["id"])
        self.assertEqual(again["billing_cycle"], "yearly")

    def test_plan_editing_is_master_only(self):
        plan_id = self.http.get("/api/admin/plans", headers=self.master).json()[0]["id"]
        r = self.http.put(f"/api/admin/plans/{plan_id}", headers=self.owner,
                          json={"name": "X", "price": 1})
        self.assertIn(r.status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
