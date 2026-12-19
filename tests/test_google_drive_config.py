import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from starlette.requests import Request

# Load the application before its Drive router to avoid importing the circular app/route pair.
import app  # noqa: F401
from gympilot_core import drive


class GoogleDriveConfigTests(unittest.TestCase):
    def test_missing_oauth_keys_are_reported_without_values(self):
        env = {
            "GOOGLE_CLIENT_ID": "id-not-to-log",
            "GOOGLE_CLIENT_SECRET": "",
            "GOOGLE_REDIRECT_URI": "https://example.test/callback",
            "TOKEN_ENCRYPTION_KEY": "key-not-to-log",
        }
        with patch.dict(os.environ, env, clear=True), self.assertLogs(
            "gympilot_core.drive", level="WARNING"
        ) as captured:
            self.assertFalse(drive.configured())
            self.assertEqual(drive.missing_settings(), ["GOOGLE_CLIENT_SECRET"])
        message = "\n".join(captured.output)
        self.assertIn("GOOGLE_CLIENT_SECRET", message)
        self.assertNotIn("id-not-to-log", message)
        self.assertNotIn("key-not-to-log", message)

    def test_drive_api_probe_calls_files_list(self):
        response = SimpleNamespace(status_code=200, text="")
        client = Mock()
        client.call.return_value = response
        with patch.object(drive.core, "Drive", return_value=client):
            drive.verify_drive_api("access-token")
        client.call.assert_called_once_with(
            "GET",
            drive.core.FILES,
            params={"pageSize": 1, "fields": "files(id)"},
        )

    def test_existing_connection_is_not_reported_connected_without_live_probe(self):
        connection = SimpleNamespace(status="CONNECTED")
        db = Mock()
        drive_client = Mock()
        drive_client.call.return_value = SimpleNamespace(status_code=403, text="")
        with patch.object(drive, "client", return_value=drive_client):
            self.assertEqual(drive.reported_status(db, connection, True), "RECONNECT")
        self.assertEqual(connection.status, "RECONNECT")

    def test_oauth_callback_does_not_connect_when_drive_probe_fails(self):
        connection = SimpleNamespace(nonce="nonce", status="NOT_CONNECTED")
        db = Mock()
        db.scalar.return_value = connection
        request = Request({
            "type": "http",
            "method": "GET",
            "path": "/api/integrations/google-drive/callback",
            "headers": [(b"cookie", b"gp_drive=nonce")],
            "query_string": b"",
            "server": ("test", 80),
            "client": ("test", 1),
            "scheme": "http",
        })
        with patch.dict(os.environ, {"GOOGLE_REDIRECT_URI": "https://example.test/callback"}), \
                patch.object(drive.core, "read_state", return_value=(7, "nonce")), \
                patch.object(drive, "token_call", return_value={
                    "access_token": "access-token",
                    "refresh_token": "refresh-token",
                    "scope": "openid email https://www.googleapis.com/auth/drive.file",
                    "expires_in": 3600,
                }), \
                patch.object(drive, "verify_drive_api", side_effect=drive.core.DriveError("API denied")):
            response = drive.callback(request, state="signed-state", code="auth-code", db=db)
        self.assertEqual(response.headers["location"], "/integrations?drive=failed")
        self.assertEqual(connection.status, "NOT_CONNECTED")


if __name__ == "__main__":
    unittest.main()
