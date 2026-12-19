import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gympilot_core import google_sheets


class GoogleSheetsTests(unittest.TestCase):
    def test_google_sa_json_alias_is_used_for_service_account(self):
        credentials = Mock()
        with patch.dict(
            os.environ,
            {"GOOGLE_SA_JSON": '{"type":"service_account"}'},
            clear=True,
        ), patch.object(
            google_sheets.service_account.Credentials,
            "from_service_account_info",
            return_value=credentials,
        ) as from_info:
            result = google_sheets._credentials()
        self.assertIs(result, credentials)
        from_info.assert_called_once_with(
            {"type": "service_account"},
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )

    def test_invalid_service_account_json_has_no_credential_text_in_error(self):
        private_value = "malformed-private-credential"
        with patch.dict(os.environ, {"GOOGLE_SA_JSON": private_value}, clear=True):
            with self.assertRaises(google_sheets.GoogleSheetsError) as caught:
                google_sheets._credentials()
        self.assertIn("credentials are invalid", str(caught.exception))
        self.assertNotIn(private_value, str(caught.exception))

    def test_member_row_contains_all_member_details(self):
        member = SimpleNamespace(
            id=12,
            code="MEM-GYM-00012",
            name="Rohit",
            phone="919999999999",
            plan="Quarterly",
            amount=2500,
            join_date="2026-12-01",
            expiry="2026-03-01",
            last_visit="2026-12-10",
            consent_wa=True,
            consent_call=False,
            opted_out=False,
            last_response_text="",
            updated_at=None,
        )
        row = google_sheets.member_row(member)
        self.assertEqual(row[:6], [12, "MEM-GYM-00012", "Rohit", "919999999999", "Quarterly", 2500])
        self.assertEqual(row[6:8], ["2026-12-01", "2026-03-01"])

    def test_backup_member_row_contains_gym_metadata(self):
        gym = SimpleNamespace(id=3, public_id="GYM-10003", name="Power Gym")
        member = SimpleNamespace(
            id=12,
            code="MEM-GYM-00012",
            name="Rohit",
            phone="919999999999",
            plan="Monthly",
            amount=1000,
            join_date="2026-12-01",
            expiry="2027-01-01",
            last_visit=None,
            consent_wa=True,
            consent_call=True,
            opted_out=False,
            last_response_text="",
            updated_at=None,
        )
        row = google_sheets._backup_member_row(gym, member)
        self.assertEqual(row[:4], ["3:12", 3, "GYM-10003", "Power Gym"])

    def test_sync_member_writes_gym_and_backup_targets(self):
        gym = SimpleNamespace(id=3, public_id="GYM-10003", name="Power Gym", google_sheet_id="gym-sheet")
        member = Mock(id=12)
        service = Mock()
        with patch.dict(
            os.environ,
            {"GOOGLE_BACKUP_SHEET_ID": "backup-sheet"},
            clear=False,
        ), patch.object(google_sheets, "_service", return_value=service), patch.object(
            google_sheets, "_ensure_tab"
        ) as ensure, patch.object(google_sheets, "_upsert") as upsert:
            result = google_sheets.sync_member(gym, member)
        self.assertEqual(result, {"status": "SYNCED", "targets": ["gym", "backup"]})
        self.assertEqual(ensure.call_count, 2)
        self.assertEqual(upsert.call_count, 2)


if __name__ == "__main__":
    unittest.main()
