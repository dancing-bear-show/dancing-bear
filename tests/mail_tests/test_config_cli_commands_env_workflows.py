"""Env-setup and Gmail-from-unified workflow command tests, plus provider detection.

Tests for mail/config_cli/commands.py command functions.
"""

from __future__ import annotations

import argparse
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.mail_tests.config_cli_helpers import _make_error_envelope, _make_ok_envelope


class TestRunEnvSetup(unittest.TestCase):
    """Tests for run_env_setup command."""

    @patch("mail.config_cli.commands.EnvSetupProducer")
    @patch("mail.config_cli.commands.EnvSetupProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_env_setup

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            venv_dir=".venv",
            no_venv=False,
            skip_install=False,
            profile=None,
            credentials=None,
            token=None,
            outlook_client_id=None,
            tenant=None,
            outlook_token=None,
            copy_gmail_example=False,
        )
        result = run_env_setup(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.EnvSetupProducer")
    @patch("mail.config_cli.commands.EnvSetupProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_two_on_error(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_env_setup

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            venv_dir=None,
            no_venv=False,
            skip_install=False,
            profile=None,
            credentials=None,
            token=None,
            outlook_client_id=None,
            tenant=None,
            outlook_token=None,
            copy_gmail_example=False,
        )
        result = run_env_setup(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 2)

    @patch("mail.config_cli.commands.EnvSetupProducer")
    @patch("mail.config_cli.commands.EnvSetupProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_venv_dir_defaults_to_dot_venv(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_env_setup

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        # venv_dir=None should default to ".venv"
        args = SimpleNamespace(
            no_venv=False,
            skip_install=False,
            profile=None,
            credentials=None,
            token=None,
            outlook_client_id=None,
            tenant=None,
            outlook_token=None,
            copy_gmail_example=False,
        )
        run_env_setup(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip

        req_arg = mock_req_consumer.call_args[0][0]
        self.assertEqual(req_arg.venv_dir, ".venv")


# ---------------------------------------------------------------------------
# New tests for missing coverage
# ---------------------------------------------------------------------------


class TestRunWorkflowsGmailFromUnified(unittest.TestCase):
    """Tests for run_workflows_gmail_from_unified."""

    def _make_args(self, **kwargs):
        defaults = dict(
            config=None,
            out_dir=None,
            delete_missing=False,
            apply=False,
            profile=None,
        )
        defaults.update(kwargs)
        return SimpleNamespace(**defaults)

    @patch("mail.config_cli.commands.resolve_filters_config", return_value="/u.yaml")
    @patch("mail.config_cli.commands.DeriveFiltersProducer")
    @patch("mail.config_cli.commands.DeriveFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_two_when_derive_fails(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls, mock_resolve
    ):
        from mail.config_cli.commands import run_workflows_gmail_from_unified

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        with tempfile.TemporaryDirectory() as tmpdir:
            args = self._make_args(out_dir=tmpdir)
            result = run_workflows_gmail_from_unified(args)
        self.assertEqual(result, 2)

    @patch("mail.config_cli.commands.resolve_filters_config", return_value="/u.yaml")
    @patch("mail.config_cli.commands.DeriveFiltersProducer")
    @patch("mail.config_cli.commands.DeriveFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_plan_only_returns_zero(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls, mock_resolve
    ):
        from mail.config_cli.commands import run_workflows_gmail_from_unified

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        with patch("mail.filters.commands.run_filters_plan") as mock_plan:
            with tempfile.TemporaryDirectory() as tmpdir:
                args = self._make_args(out_dir=tmpdir, apply=False)
                result = run_workflows_gmail_from_unified(args)
            mock_plan.assert_called_once()
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.resolve_filters_config", return_value="/u.yaml")
    @patch("mail.config_cli.commands.DeriveFiltersProducer")
    @patch("mail.config_cli.commands.DeriveFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_apply_flag_calls_sync(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls, mock_resolve
    ):
        from mail.config_cli.commands import run_workflows_gmail_from_unified

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        with (
            patch("mail.filters.commands.run_filters_plan"),
            patch("mail.filters.commands.run_filters_sync") as mock_sync,
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                args = self._make_args(out_dir=tmpdir, apply=True)
                result = run_workflows_gmail_from_unified(args)
            mock_sync.assert_called_once()
        self.assertEqual(result, 0)


class TestDetectGmailAvailable(unittest.TestCase):
    """Tests for _detect_gmail_available."""

    def test_returns_false_on_exception(self):
        from mail.config_cli.commands import _detect_gmail_available

        with patch(
            "mail.config_resolver.resolve_paths_profile",
            side_effect=RuntimeError("no config"),
        ):
            args = argparse.Namespace(profile=None)
            result = _detect_gmail_available(args)
        self.assertFalse(result)

    def test_returns_false_when_neither_path_exists(self):
        from mail.config_cli.commands import _detect_gmail_available

        with patch(
            "mail.config_resolver.resolve_paths_profile",
            return_value=("/nonexistent/creds.json", "/nonexistent/token.json"),
        ):
            args = argparse.Namespace(profile=None)
            result = _detect_gmail_available(args)
        self.assertFalse(result)

    def test_returns_true_when_cred_path_exists(self):
        import os

        from mail.config_cli.commands import _detect_gmail_available

        with tempfile.NamedTemporaryFile(delete=False) as f:
            tmp = f.name
        try:
            with patch(
                "mail.config_resolver.resolve_paths_profile",
                return_value=(tmp, "/nonexistent/token.json"),
            ):
                args = argparse.Namespace(profile=None)
                result = _detect_gmail_available(args)
            self.assertTrue(result)
        finally:
            os.unlink(tmp)


class TestDetectOutlookAvailable(unittest.TestCase):
    """Tests for _detect_outlook_available."""

    def test_returns_true_when_client_id_resolved(self):
        from mail.config_cli.commands import _detect_outlook_available

        with patch(
            "mail.outlook.helpers.resolve_outlook_args",
            return_value=("client-id-123", None, None, None),
        ):
            args = argparse.Namespace(profile=None, accounts_config=None, account=None)
            result = _detect_outlook_available(args)
        self.assertTrue(result)

    def test_returns_false_when_no_client_id(self):
        from mail.config_cli.commands import _detect_outlook_available

        with patch(
            "mail.outlook.helpers.resolve_outlook_args",
            return_value=(None, None, None, None),
        ):
            args = argparse.Namespace(profile=None, accounts_config=None, account=None)
            result = _detect_outlook_available(args)
        self.assertFalse(result)

    def test_returns_false_on_exception(self):
        from mail.config_cli.commands import _detect_outlook_available

        with patch(
            "mail.outlook.helpers.resolve_outlook_args",
            side_effect=RuntimeError("no config"),
        ):
            args = argparse.Namespace(profile=None, accounts_config=None, account=None)
            result = _detect_outlook_available(args)
        self.assertFalse(result)
