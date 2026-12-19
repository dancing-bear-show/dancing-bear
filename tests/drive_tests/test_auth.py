"""Drive auth: profile path resolution and token scope guard."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock
import warnings

from core.cli_errors import AuthError, ConfigError
from drive import auth


class TestPythonEolWarningFilter(unittest.TestCase):
    """drive.auth hides google.api_core's 3.11 EOL notice and nothing else."""

    def _emit(self, module: str) -> list:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("default")
            auth.silence_python_eol_notice()
            warnings.warn_explicit(
                "Python 3.11 support ends", FutureWarning, "x.py", 1, module=module
            )
        return caught

    def test_api_core_version_notice_is_hidden(self):
        self.assertEqual(self._emit("google.api_core._python_version_support"), [])

    def test_build_service_installs_filter_before_google_imports(self):
        calls: list[str] = []
        with (
            unittest.mock.patch.object(
                auth, "silence_python_eol_notice", side_effect=lambda: calls.append("filter")
            ),
            unittest.mock.patch.object(
                auth, "load_credentials", side_effect=lambda _p: calls.append("creds")
            ),
            unittest.mock.patch(
                "googleapiclient.discovery.build",
                side_effect=lambda *a, **k: calls.append("build"),
            ),
        ):
            auth.build_service(auth.DrivePaths(credentials="c.json", token="t.json"))  # nosec B106 - test paths
        self.assertEqual(calls[0], "filter")

    def test_other_future_warnings_still_show(self):
        for module in ("google.api_core.retry", "drive.client", "googleapiclient.discovery"):
            with self.subTest(module=module):
                self.assertEqual(len(self._emit(module)), 1)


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

    # -- paths that do not end in a refresh failure ---------------------------

    _FROM_FILE = "google.oauth2.credentials.Credentials.from_authorized_user_file"
    _FROM_SECRETS = "google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file"

    def _write_token(self, tmp: str) -> str:
        token = os.path.join(tmp, "drive_token.json")
        with open(token, "w", encoding="utf-8") as fh:
            json.dump({"scopes": auth.SCOPES}, fh)
        return token

    def test_valid_saved_token_is_reused_without_refresh_or_browser(self) -> None:
        creds = unittest.mock.Mock(valid=True)
        with tempfile.TemporaryDirectory() as tmp:
            token = self._write_token(tmp)
            with (
                unittest.mock.patch(self._FROM_FILE, return_value=creds) as from_file,
                unittest.mock.patch(self._FROM_SECRETS) as from_secrets,
            ):
                got = auth.load_credentials(auth.DrivePaths("/c.json", token))
        self.assertIs(got, creds)
        from_file.assert_called_once_with(token, auth.SCOPES)
        creds.refresh.assert_not_called()
        from_secrets.assert_not_called()

    def test_expired_token_refreshes_and_is_saved_owner_only(self) -> None:
        creds = unittest.mock.Mock(valid=False, expired=True, refresh_token="rt")  # nosec B106 - fake value
        creds.to_json.return_value = '{"refreshed": true}'
        with tempfile.TemporaryDirectory() as tmp:
            token = self._write_token(tmp)
            with (
                unittest.mock.patch(self._FROM_FILE, return_value=creds),
                unittest.mock.patch(self._FROM_SECRETS) as from_secrets,
            ):
                got = auth.load_credentials(auth.DrivePaths("/c.json", token))
            with open(token, encoding="utf-8") as fh:
                saved = fh.read()
            mode = os.stat(token).st_mode & 0o777
        self.assertIs(got, creds)
        creds.refresh.assert_called_once()
        self.assertEqual(saved, '{"refreshed": true}')
        self.assertEqual(mode, 0o600)
        from_secrets.assert_not_called()  # a refreshable token never opens the browser

    def test_first_run_opens_browser_flow_and_saves_token(self) -> None:
        minted = unittest.mock.Mock()
        minted.to_json.return_value = '{"new": true}'
        flow = unittest.mock.Mock()
        flow.run_local_server.return_value = minted
        with tempfile.TemporaryDirectory() as tmp:
            client = os.path.join(tmp, "credentials.json")
            with open(client, "w", encoding="utf-8") as fh:
                fh.write("{}")
            token = os.path.join(tmp, "sub", "drive_token.json")  # does not exist yet
            with (
                unittest.mock.patch(self._FROM_SECRETS, return_value=flow) as from_secrets,
                unittest.mock.patch(self._FROM_FILE) as from_file,
            ):
                got = auth.load_credentials(auth.DrivePaths(client, token))
            with open(token, encoding="utf-8") as fh:
                saved = fh.read()
            mode = os.stat(token).st_mode & 0o777
        self.assertIs(got, minted)
        from_secrets.assert_called_once_with(client, auth.SCOPES)
        flow.run_local_server.assert_called_once_with(port=0)
        from_file.assert_not_called()  # no token file existed to load
        self.assertEqual(saved, '{"new": true}')
        self.assertEqual(mode, 0o600)

    def test_missing_oauth_client_file_is_config_error_before_browser(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = os.path.join(tmp, "missing-credentials.json")
            token = os.path.join(tmp, "drive_token.json")
            with (
                unittest.mock.patch(self._FROM_SECRETS) as from_secrets,
                self.assertRaises(ConfigError) as ctx,
            ):
                auth.load_credentials(auth.DrivePaths(client, token))
            token_written = os.path.exists(token)
        self.assertIn(client, str(ctx.exception))
        self.assertIn("[drive.<profile>]", ctx.exception.hint or "")
        from_secrets.assert_not_called()
        self.assertFalse(token_written)

    def test_expired_token_without_refresh_token_falls_back_to_browser(self) -> None:
        stale = unittest.mock.Mock(valid=False, expired=True, refresh_token=None)
        minted = unittest.mock.Mock()
        minted.to_json.return_value = "{}"
        flow = unittest.mock.Mock()
        flow.run_local_server.return_value = minted
        with tempfile.TemporaryDirectory() as tmp:
            client = os.path.join(tmp, "credentials.json")
            with open(client, "w", encoding="utf-8") as fh:
                fh.write("{}")
            token = self._write_token(tmp)
            with (
                unittest.mock.patch(self._FROM_FILE, return_value=stale),
                unittest.mock.patch(self._FROM_SECRETS, return_value=flow),
            ):
                got = auth.load_credentials(auth.DrivePaths(client, token))
        self.assertIs(got, minted)
        stale.refresh.assert_not_called()

    def test_missing_google_auth_libraries_give_config_error(self) -> None:
        blocked = {"google_auth_oauthlib": None, "google_auth_oauthlib.flow": None}
        with unittest.mock.patch.dict(sys.modules, blocked), self.assertRaises(ConfigError) as ctx:
            auth.load_credentials(auth.DrivePaths("/c.json", "/t.json"))
        self.assertIn("not installed", str(ctx.exception))
        self.assertIn("pip install", ctx.exception.hint or "")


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

    def test_rewriting_existing_loose_token_tightens_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "drive_token.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("old")
            os.chmod(path, 0o644)
            creds = unittest.mock.Mock()
            creds.to_json.return_value = "new"
            auth._save_token(creds, path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "new")


class TestSadPathAuthHelpers(unittest.TestCase):
    """Edge inputs for resolve_paths, _save_token and silence_python_eol_notice."""

    def _ini(self, sections: dict[str, dict[str, str]]):
        return unittest.mock.patch("drive.auth.read_credential_ini_merged", return_value=sections)

    def test_profile_does_not_fall_back_to_bare_drive_section(self) -> None:
        ini = {"drive": {"token": "/bare_token.json"}}
        with self._ini(ini):
            with_profile = auth.resolve_paths("me")
            without_profile = auth.resolve_paths()
        self.assertEqual(without_profile.token, "/bare_token.json")  # positive control
        self.assertNotEqual(with_profile.token, "/bare_token.json")
        self.assertTrue(with_profile.token.endswith("drive_token.json"))

    def test_empty_explicit_args_fall_through_to_ini_values(self) -> None:
        ini = {"drive": {"credentials": "/ini_c.json", "token": "/ini_t.json"}}
        with self._ini(ini):
            paths = auth.resolve_paths(
                credentials="",
                token="",  # nosec B106 - test file path, not a secret
            )
        self.assertEqual(paths, auth.DrivePaths("/ini_c.json", "/ini_t.json"))

    def test_empty_ini_values_fall_through_to_defaults(self) -> None:
        with self._ini({"drive": {"credentials": "", "token": ""}}):
            paths = auth.resolve_paths()
        self.assertTrue(paths.credentials.endswith("credentials.json"))
        self.assertTrue(paths.token.endswith("drive_token.json"))

    def test_save_token_bare_filename_writes_in_cwd(self) -> None:
        creds = unittest.mock.Mock()
        creds.to_json.return_value = "{}"
        with tempfile.TemporaryDirectory() as tmp:
            old = os.getcwd()
            os.chdir(tmp)
            self.addCleanup(os.chdir, old)
            auth._save_token(creds, "drive_token.json")
            exists = os.path.exists(os.path.join(tmp, "drive_token.json"))
            os.chdir(old)
        self.assertTrue(exists)

    def test_eol_filter_does_not_hide_other_categories_from_same_module(self) -> None:
        module = "google.api_core._python_version_support"
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("default")
            auth.silence_python_eol_notice()
            warnings.warn_explicit("x", FutureWarning, "x.py", 1, module=module)
            warnings.warn_explicit("y", UserWarning, "x.py", 2, module=module)
        self.assertEqual([str(w.message) for w in caught], ["y"])

    def test_eol_filter_is_not_duplicated_by_repeat_calls(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("default")
            auth.silence_python_eol_notice()
            first = len(warnings.filters)
            auth.silence_python_eol_notice()
            self.assertEqual(len(warnings.filters), first)


if __name__ == "__main__":
    unittest.main()
