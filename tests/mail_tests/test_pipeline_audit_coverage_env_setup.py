"""Coverage uplift tests for mail.config_cli.pipeline_audit: EnvSetup paths.

Paths that would create a real venv, run pip, or write ~/.config/credentials.ini
are intentionally skipped.
"""

from __future__ import annotations

import io
import os
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

from core.pipeline import ResultEnvelope
from mail.config_cli.pipeline_audit import (
    # Pipeline classes
    EnvSetupProducer,
    EnvSetupRequest,
    EnvSetupResult,
    # Pure helpers
    _install_venv_packages,
    _make_bin_scripts_executable,
    _resolve_gmail_cred_paths,
    _setup_venv,
)

# ---------------------------------------------------------------------------
# EnvSetup helpers — unit tests with mocks to avoid real subprocess / venv
# ---------------------------------------------------------------------------


class InstallVenvPackagesTests(TestCase):
    """Tests for _install_venv_packages (lines 201-209)."""

    def test_raises_file_not_found_when_python_absent(self):
        # Sad path: python binary not in venv
        with tempfile.TemporaryDirectory() as td:
            venv_dir = Path(td) / "venv"
            venv_dir.mkdir()
            with self.assertRaises(FileNotFoundError):
                _install_venv_packages(venv_dir)

    def test_raises_value_error_when_python_path_escapes_venv(self):
        # Sad path: python exists but resolves outside venv dir (symlink escape)
        with tempfile.TemporaryDirectory() as td:
            venv_dir = Path(td) / "venv"
            (venv_dir / "bin").mkdir(parents=True)
            py = venv_dir / "bin" / "python"
            # Make python a symlink pointing outside the venv
            py.symlink_to("/usr/bin/python3")
            with self.assertRaises(ValueError):
                _install_venv_packages(venv_dir)

    def test_happy_path_via_mock_calls_install(self):
        # Test that _install_venv_packages is called by _setup_venv when skip_install=False.
        with tempfile.TemporaryDirectory() as td:
            venv_dir = Path(td) / "venv"
            venv_dir.mkdir()
            with patch("mail.config_cli.pipeline_audit._install_venv_packages") as mock_install:
                with patch("mail.config_cli.pipeline_audit._make_bin_scripts_executable"):
                    _setup_venv(venv_dir, skip_install=False)
            mock_install.assert_called_once_with(venv_dir)

    def test_subprocess_run_called_for_valid_venv_python(self):
        # Lines 208-209: subprocess.run called when python exists and path is safe
        with tempfile.TemporaryDirectory() as td:
            venv_dir = Path(td) / "venv"
            bin_dir = venv_dir / "bin"
            bin_dir.mkdir(parents=True)
            # Create a python symlink pointing to a real interpreter inside the venv dir
            # We simulate by making a regular file (not symlink) — resolve() stays in venv_dir
            py = bin_dir / "python"
            py.touch()
            with patch("subprocess.run") as mock_run:
                # Patch Path.exists to return True for py, and Path.resolve to keep path inside venv
                def fake_resolve(self):
                    # Return self (so path stays in venv_dir tree)
                    import pathlib

                    return pathlib.Path(str(self))

                with patch.object(Path, "resolve", fake_resolve):
                    with patch.object(Path, "exists", return_value=True):
                        _install_venv_packages(venv_dir)
            self.assertEqual(2, mock_run.call_count)


class MakeBinScriptsExecutableTests(TestCase):
    """Tests for _make_bin_scripts_executable (lines 214-220)."""

    def test_no_error_when_bin_files_do_not_exist(self):
        # Happy path: files don't exist, nothing to chmod
        with patch.object(Path, "exists", return_value=False):
            _make_bin_scripts_executable()  # should not raise

    def test_chmod_called_when_bin_exists(self):
        # Happy path: file exists and is chmod-able
        with patch.object(Path, "exists", return_value=True):
            fake_stat = MagicMock()
            fake_stat.st_mode = 0o644
            with patch.object(Path, "stat", return_value=fake_stat):
                with patch("os.chmod") as mock_chmod:
                    _make_bin_scripts_executable()
        # chmod called at least once (for bin/mail which exists)
        self.assertGreater(mock_chmod.call_count, 0)

    def test_os_error_on_chmod_does_not_raise(self):
        # Sad path: OSError from chmod is swallowed
        with patch.object(Path, "exists", return_value=True):
            fake_stat = MagicMock()
            fake_stat.st_mode = 0o644
            with patch.object(Path, "stat", return_value=fake_stat):
                with patch("os.chmod", side_effect=OSError("permission denied")):
                    _make_bin_scripts_executable()  # must not propagate


class SetupVenvTests(TestCase):
    """Tests for _setup_venv (lines 225-233)."""

    def test_skips_creation_when_venv_already_exists(self):
        with tempfile.TemporaryDirectory() as td:
            venv_dir = Path(td) / "venv"
            venv_dir.mkdir()
            with patch("mail.config_cli.pipeline_audit._install_venv_packages") as mock_install:
                with patch("mail.config_cli.pipeline_audit._make_bin_scripts_executable"):
                    result = _setup_venv(venv_dir, skip_install=True)
            self.assertFalse(result)
            mock_install.assert_not_called()

    def test_creates_venv_when_dir_absent(self):
        with tempfile.TemporaryDirectory() as td:
            venv_dir = Path(td) / "newvenv"
            with patch("venv.EnvBuilder") as mock_builder:
                with patch("mail.config_cli.pipeline_audit._install_venv_packages"):
                    with patch("mail.config_cli.pipeline_audit._make_bin_scripts_executable"):
                        result = _setup_venv(venv_dir, skip_install=True)
            self.assertTrue(result)
            mock_builder.return_value.create.assert_called_once_with(str(venv_dir))

    def test_calls_install_when_skip_install_false(self):
        with tempfile.TemporaryDirectory() as td:
            venv_dir = Path(td) / "venv"
            venv_dir.mkdir()
            with patch("mail.config_cli.pipeline_audit._install_venv_packages") as mock_install:
                with patch("mail.config_cli.pipeline_audit._make_bin_scripts_executable"):
                    _setup_venv(venv_dir, skip_install=False)
            mock_install.assert_called_once_with(venv_dir)


class ResolveGmailCredPathsTests(TestCase):
    """Tests for _resolve_gmail_cred_paths (lines 241-253)."""

    def _make_payload(self, **kwargs):
        defaults = dict(
            credentials=None,
            token=None,
            copy_gmail_example=False,
            outlook_client_id=None,
            tenant=None,
            outlook_token=None,
        )
        defaults.update(kwargs)
        return MagicMock(**defaults)

    def test_no_credentials_no_copy_returns_none_none(self):
        # Happy path: no cred, no copy_gmail_example
        payload = self._make_payload()
        cred, tok = _resolve_gmail_cred_paths(
            payload, lambda x: x, lambda: "/default/cred.json", lambda: "/default/tok.json"
        )
        self.assertIsNone(cred)
        self.assertIsNone(tok)

    def test_cred_path_set_but_no_token_sets_default_tok(self):
        # Line 252: cred_path set, tok_path is None — default tok assigned
        payload = self._make_payload(credentials="/path/to/cred.json", token=None)
        cred, tok = _resolve_gmail_cred_paths(
            payload, lambda x: x, lambda: "/default/cred.json", lambda: "/default/tok.json"
        )
        self.assertEqual("/path/to/cred.json", cred)
        self.assertEqual("/default/tok.json", tok)

    def test_both_cred_and_token_set_returns_them_unchanged(self):
        # "/t.json" is a token-cache FILE PATH, not a password; B106 matches on
        # the kwarg name containing "token".
        payload = self._make_payload(credentials="/c.json", token="/t.json")  # nosec B106
        cred, tok = _resolve_gmail_cred_paths(
            payload, lambda x: x, lambda: "/dc.json", lambda: "/dt.json"
        )
        self.assertEqual("/c.json", cred)
        self.assertEqual("/t.json", tok)

    def test_copy_gmail_example_copies_when_example_exists_and_dest_absent(self):
        # Lines 244-250: copy_gmail_example=True, example exists, dest absent — file is copied
        with tempfile.TemporaryDirectory() as td:
            old_cwd = os.getcwd()
            try:
                # Create credentials.example.json in our temp CWD
                example = Path(td) / "credentials.example.json"
                example.write_text('{"example": true}', encoding="utf-8")
                os.chdir(td)

                dest = Path(td) / "creds" / "cred.json"
                payload = self._make_payload(copy_gmail_example=True, credentials=None, token=None)
                cred, _ = _resolve_gmail_cred_paths(
                    payload,
                    lambda x: x,
                    lambda: str(dest),
                    lambda: str(dest.parent / "tok.json"),
                )
                # dest was absent and example existed — should have been copied
                self.assertEqual(str(dest), cred)
                self.assertTrue(dest.exists())
            finally:
                os.chdir(old_cwd)

    def test_copy_gmail_example_os_error_prints_warning(self):
        # Lines 249-250: OSError during copy prints a warning and leaves cred_path None
        payload = self._make_payload(copy_gmail_example=True, credentials=None, token=None)
        with patch("mail.config_cli.pipeline_audit.Path") as MockPath:
            ex_mock = MagicMock()
            ex_mock.exists.return_value = True
            ex_mock.read_text.side_effect = OSError("read failed")
            dest_mock = MagicMock()
            dest_mock.exists.return_value = False
            dest_mock.parent.mkdir = MagicMock()
            dest_mock.write_text = MagicMock(side_effect=OSError("write failed"))
            str_dest_mock = MagicMock()
            str_dest_mock.__str__ = MagicMock(return_value="/dest.json")
            MockPath.side_effect = lambda s: ex_mock if "example" in str(s) else dest_mock
            import io as _io

            err_buf = _io.StringIO()
            import sys as _sys

            with patch.object(_sys, "stderr", err_buf):
                cred, _ = _resolve_gmail_cred_paths(
                    payload, lambda x: x, lambda: "/dest.json", lambda: "/tok.json"
                )
            # cred_path remains None since OSError was raised
            self.assertIsNone(cred)
            self.assertIn("Warning", err_buf.getvalue())

    def test_copy_gmail_example_skips_when_dest_already_exists(self):
        # Sad path for copy_gmail_example: dest exists, skip copy
        payload = self._make_payload(copy_gmail_example=True, credentials=None, token=None)
        with patch("mail.config_cli.pipeline_audit.Path") as MockPath:
            ex_mock = MagicMock()
            ex_mock.exists.return_value = True
            dest_mock = MagicMock()
            dest_mock.exists.return_value = True  # already exists
            MockPath.side_effect = lambda s: ex_mock if "example" in str(s) else dest_mock
            cred, _ = _resolve_gmail_cred_paths(
                payload, lambda x: x, lambda: "/dest.json", lambda: "/tok.json"
            )
            # cred should remain None since dest already exists
            self.assertIsNone(cred)


class EnvSetupProcessorTests(TestCase):
    """Tests for EnvSetupProcessor._process_safe (lines 257-297)."""

    def _run_processor(self, **kwargs):
        from mail.config_cli.pipeline_audit import EnvSetupProcessor

        req = EnvSetupRequest(**kwargs)
        return EnvSetupProcessor().process(req)

    def test_no_venv_skips_setup_venv(self):
        # Line 266-267: no_venv=True skips _setup_venv
        with patch("mail.config_cli.pipeline_audit._setup_venv") as mock_setup:
            with patch(
                "mail.config_cli.pipeline_audit._resolve_gmail_cred_paths",
                return_value=(None, None),
            ):
                result = self._run_processor(
                    no_venv=True,
                    skip_install=True,
                    profile=None,
                    credentials=None,
                    token=None,
                    outlook_client_id=None,
                    tenant=None,
                    outlook_token=None,
                    copy_gmail_example=False,
                )
        self.assertTrue(result.ok())
        mock_setup.assert_not_called()

    def test_with_venv_calls_setup_venv(self):
        # Line 267: no_venv=False calls _setup_venv
        with patch("mail.config_cli.pipeline_audit._setup_venv", return_value=True) as mock_setup:
            with patch(
                "mail.config_cli.pipeline_audit._resolve_gmail_cred_paths",
                return_value=(None, None),
            ):
                result = self._run_processor(
                    no_venv=False,
                    venv_dir="/tmp/testvenv",  # nosec B108 - test path, never accessed
                    skip_install=True,
                    profile=None,
                    credentials=None,
                    token=None,
                    outlook_client_id=None,
                    tenant=None,
                    outlook_token=None,
                    copy_gmail_example=False,
                )
        self.assertTrue(result.ok())
        mock_setup.assert_called_once()
        self.assertTrue(result.payload.venv_created)

    def test_profile_saved_when_credentials_provided(self):
        # Lines 277-278 and 281->293: non-None cred paths cause mkdir + persist_profile_settings
        with tempfile.TemporaryDirectory() as td:
            cred = os.path.join(td, "creds", "cred.json")
            tok = os.path.join(td, "tokens", "tok.json")
            with patch("mail.config_cli.pipeline_audit._setup_venv", return_value=False):
                with patch(
                    "mail.config_cli.pipeline_audit._resolve_gmail_cred_paths",
                    return_value=(cred, tok),
                ):
                    with patch("mail.config_resolver.persist_profile_settings") as mock_persist:
                        result = self._run_processor(
                            no_venv=True,
                            skip_install=True,
                            profile="test_profile",
                            credentials=cred,
                            token=tok,
                            outlook_client_id=None,
                            tenant=None,
                            outlook_token=None,
                            copy_gmail_example=False,
                        )
        self.assertTrue(result.ok())
        self.assertTrue(result.payload.profile_saved)
        mock_persist.assert_called_once()

    def test_oserror_from_mkdir_is_swallowed(self):
        # Lines 277-278: OSError from mkdir is caught and ignored
        with tempfile.TemporaryDirectory() as td:
            cred = os.path.join(td, "creds", "cred.json")
            with patch("mail.config_cli.pipeline_audit._setup_venv", return_value=False):
                with patch(
                    "mail.config_cli.pipeline_audit._resolve_gmail_cred_paths",
                    return_value=(cred, None),
                ):
                    with patch("mail.config_resolver.persist_profile_settings"):
                        with patch("pathlib.Path.mkdir", side_effect=OSError("permission denied")):
                            result = self._run_processor(
                                no_venv=True,
                                skip_install=True,
                                profile=None,
                                credentials=cred,
                                token=None,
                                outlook_client_id=None,
                                tenant=None,
                                outlook_token=None,
                                copy_gmail_example=False,
                            )
            # OSError is swallowed, processor still returns a result
            self.assertTrue(result.ok())

    def test_profile_not_saved_when_no_credentials(self):
        # Line 280: profile_saved=False when no credentials
        with patch("mail.config_cli.pipeline_audit._setup_venv", return_value=False):
            with patch(
                "mail.config_cli.pipeline_audit._resolve_gmail_cred_paths",
                return_value=(None, None),
            ):
                result = self._run_processor(
                    no_venv=True,
                    skip_install=True,
                    profile=None,
                    credentials=None,
                    token=None,
                    outlook_client_id=None,
                    tenant=None,
                    outlook_token=None,
                    copy_gmail_example=False,
                )
        self.assertTrue(result.ok())
        self.assertFalse(result.payload.profile_saved)


class EnvSetupProducerTests(TestCase):
    """Tests for EnvSetupProducer._produce_success (lines 302-306)."""

    def _make_envelope(self, profile_saved: bool) -> ResultEnvelope:
        payload = EnvSetupResult(
            venv_created=False,
            profile_saved=profile_saved,
            message="Environment setup complete.",
        )
        return ResultEnvelope(status="success", payload=payload)

    def test_produce_success_with_profile_saved_prints_persisted(self):
        # Line 302-303: profile_saved=True
        envelope = self._make_envelope(profile_saved=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            EnvSetupProducer().produce(envelope)
        out = buf.getvalue()
        self.assertIn("Persisted settings", out)
        self.assertIn("Environment setup complete.", out)

    def test_produce_success_without_profile_saved_prints_skipped(self):
        # Line 305: profile_saved=False — else branch
        envelope = self._make_envelope(profile_saved=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            EnvSetupProducer().produce(envelope)
        out = buf.getvalue()
        self.assertIn("skipped INI write", out)
        self.assertIn("Environment setup complete.", out)
