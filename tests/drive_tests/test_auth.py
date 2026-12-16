"""Drive auth: profile path resolution and token scope guard."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import unittest.mock

from core.cli_errors import AuthError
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
        self.assertEqual(paths.token, auth.DEFAULT_TOKEN)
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
