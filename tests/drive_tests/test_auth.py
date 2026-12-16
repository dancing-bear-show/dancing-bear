"""Drive auth: profile path resolution and token scope guard."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock

from core.cli_errors import AuthError, ConfigError
from drive import auth


class TestResolvePaths(unittest.TestCase):
    def _ini(self, sections: dict[str, dict[str, str]]):
        return unittest.mock.patch("drive.auth.read_credential_ini_merged", return_value=sections)

    def test_profile_section_supplies_paths(self) -> None:
        ini = {"drive.me": {"credentials": "/c/creds.json", "token": "/c/drive_tok.json"}}
        with self._ini(ini):
            paths = auth.resolve_paths("me")
        self.assertEqual(paths, auth.DrivePaths("/c/creds.json", "/c/drive_tok.json"))

    def test_other_profile_and_mail_sections_are_ignored(self) -> None:
        ini = {
            "drive.other": {"token": "/other.json"},
            "mail.me": {"token": "/gmail_token.json"},
        }
        with self._ini(ini):
            paths = auth.resolve_paths("me")
        self.assertTrue(paths.token.endswith("drive_token.json"))
        self.assertNotEqual(paths.token, "/gmail_token.json")

    def test_explicit_args_win_over_ini(self) -> None:
        ini = {"drive": {"credentials": "/c.json", "token": "/t.json"}}
        with self._ini(ini):
            paths = auth.resolve_paths(
                None,
                credentials="/x.json",
                token="/y.json",  # nosec B106 - test file path, not a secret
            )
        self.assertEqual(paths, auth.DrivePaths("/x.json", "/y.json"))

    def test_defaults_use_separate_drive_token(self) -> None:
        with self._ini({}):
            paths = auth.resolve_paths()
        self.assertTrue(paths.token.endswith("drive_token.json"))
        self.assertTrue(paths.credentials.endswith("credentials.json"))

    def test_defaults_follow_credentials_env_at_call_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ini = os.path.join(tmp, "custom", "credentials.ini")
            with self._ini({}), unittest.mock.patch.dict(os.environ, {"CREDENTIALS": ini}):
                paths = auth.resolve_paths()
        self.assertEqual(paths.token, os.path.join(tmp, "custom", "drive_token.json"))
        self.assertEqual(paths.credentials, os.path.join(tmp, "custom", "credentials.json"))

    def test_tilde_expanded(self) -> None:
        with self._ini({"drive": {"token": "~/t.json"}}):
            paths = auth.resolve_paths()
        self.assertEqual(paths.token, os.path.expanduser("~/t.json"))


class TestScopeGuard(unittest.TestCase):
    def _token_file(self, scopes: list[str]) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "token.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"scopes": scopes}, fh)
        return path

    def test_scope_is_narrow_drive_file(self) -> None:
        self.assertEqual(auth.SCOPES, ["https://www.googleapis.com/auth/drive.file"])

    def test_gmail_token_is_refused(self) -> None:
        path = self._token_file(["https://www.googleapis.com/auth/gmail.modify"])
        with self.assertRaises(AuthError):
            auth._check_scope(path)

    def test_drive_token_is_accepted(self) -> None:
        path = self._token_file(auth.SCOPES)
        auth._check_scope(path)  # no raise

    def test_token_without_recorded_scopes_is_accepted(self) -> None:
        auth._check_scope(self._token_file([]))


class TestLoadCredentials(unittest.TestCase):
    def test_refresh_failure_becomes_auth_error_with_token_path_hint(self) -> None:
        from google.auth.exceptions import RefreshError

        creds = unittest.mock.Mock(valid=False, expired=True)
        creds.refresh_token = "SECRET-RT"  # nosec B105 - fake value, asserted absent from output
        creds.refresh.side_effect = RefreshError("invalid_grant")
        with tempfile.TemporaryDirectory() as tmp:
            token = os.path.join(tmp, "drive_token.json")
            with open(token, "w", encoding="utf-8") as fh:
                json.dump({"scopes": auth.SCOPES}, fh)
            patch = unittest.mock.patch(
                "google.oauth2.credentials.Credentials.from_authorized_user_file",
                return_value=creds,
            )
            with patch, self.assertRaises(AuthError) as ctx:
                auth.load_credentials(auth.DrivePaths("/c.json", token))
        self.assertIn(token, ctx.exception.hint or "")
        self.assertIn("re-run", ctx.exception.hint or "")
        self.assertNotIn("SECRET-RT", str(ctx.exception) + (ctx.exception.hint or ""))


class TestBuildService(unittest.TestCase):
    def test_missing_googleapiclient_gives_config_error(self) -> None:
        blocked = {"googleapiclient": None, "googleapiclient.discovery": None}
        with unittest.mock.patch.dict(sys.modules, blocked), self.assertRaises(ConfigError) as ctx:
            auth.build_service(auth.DrivePaths("/c.json", "/t.json"))
        self.assertIn("not installed", str(ctx.exception))
        self.assertIn("pip install", ctx.exception.hint or "")


class TestSaveToken(unittest.TestCase):
    def test_token_file_is_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sub", "drive_token.json")
            creds = unittest.mock.Mock()
            creds.to_json.return_value = '{"k": "v"}'
            auth._save_token(creds, path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), '{"k": "v"}')


if __name__ == "__main__":
    unittest.main()
