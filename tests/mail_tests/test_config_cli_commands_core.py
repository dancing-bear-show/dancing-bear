"""Auth, backup and cache command tests (run_auth, run_backup, cache stats/clear/prune).

Tests for mail/config_cli/commands.py command functions.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tests.mail_tests.config_cli_helpers import _make_error_envelope, _make_ok_envelope
from tests.mail_tests.fixtures import make_args


class TestRunAuth(unittest.TestCase):
    """Tests for run_auth command."""

    @patch("mail.config_cli.commands.AuthProducer")
    @patch("mail.config_cli.commands.AuthProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_auth

        payload = MagicMock()
        payload.success = True
        envelope = _make_ok_envelope(payload=payload)
        mock_processor_cls.return_value.process.return_value = envelope

        args = make_args(validate=False)
        result = run_auth(args)
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.AuthProducer")
    @patch("mail.config_cli.commands.AuthProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_one_on_failure(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_auth

        payload = MagicMock()
        payload.success = False
        payload.message = "Auth failed"
        envelope = _make_ok_envelope(payload=payload)
        mock_processor_cls.return_value.process.return_value = envelope

        args = make_args(validate=False)
        result = run_auth(args)
        self.assertEqual(result, 1)

    @patch("mail.config_cli.commands.AuthProducer")
    @patch("mail.config_cli.commands.AuthProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_validate_returns_two_when_not_found(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_auth

        payload = MagicMock()
        payload.success = False
        payload.message = "Token not found"
        envelope = _make_ok_envelope(payload=payload)
        mock_processor_cls.return_value.process.return_value = envelope

        args = make_args(validate=True)
        result = run_auth(args)
        self.assertEqual(result, 2)

    @patch("mail.config_cli.commands.AuthProducer")
    @patch("mail.config_cli.commands.AuthProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_validate_returns_three_on_other_error(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_auth

        payload = MagicMock()
        payload.success = False
        payload.message = "Permission denied"
        envelope = _make_ok_envelope(payload=payload)
        mock_processor_cls.return_value.process.return_value = envelope

        args = make_args(validate=True)
        result = run_auth(args)
        self.assertEqual(result, 3)

    @patch("mail.config_cli.commands.AuthProducer")
    @patch("mail.config_cli.commands.AuthProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_no_payload_returns_zero(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_auth

        envelope = _make_ok_envelope(payload=None)
        mock_processor_cls.return_value.process.return_value = envelope

        args = make_args(validate=False)
        result = run_auth(args)
        self.assertEqual(result, 0)


class TestRunBackup(unittest.TestCase):
    """Tests for run_backup command."""

    @patch("mail.config_cli.commands.BackupProducer")
    @patch("mail.config_cli.commands.BackupProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_backup

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = make_args(out_dir=None)
        result = run_backup(args)
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.BackupProducer")
    @patch("mail.config_cli.commands.BackupProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_one_on_error(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_backup

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = make_args(out_dir=None)
        result = run_backup(args)
        self.assertEqual(result, 1)


class TestRunCacheStatsAndClear(unittest.TestCase):
    """Tests for run_cache_stats and run_cache_clear commands.

    Both commands share the same shape: patch RequestConsumer/Processor/Producer
    for the command, run it against a bare `cache` arg, and assert the exit code
    that mirrors envelope success/error. Table-driven over (case name, patched
    class prefix, entry point name) to avoid duplicating that scaffolding per
    command.
    """

    _CACHE_COMMANDS = [
        ("cache_stats", "CacheStats", "run_cache_stats"),
        ("cache_clear", "CacheClear", "run_cache_clear"),
    ]

    def _run_cache_command(self, command_prefix, entry_point_name, envelope):
        """Patch the command's Producer/Processor/RequestConsumer and invoke it."""
        module = "mail.config_cli.commands"
        with (
            patch(f"{module}.{command_prefix}Producer"),
            patch(f"{module}.{command_prefix}Processor") as mock_processor_cls,
            patch(f"{module}.RequestConsumer"),
        ):
            mock_processor_cls.return_value.process.return_value = envelope

            from mail.config_cli import commands

            entry_point = getattr(commands, entry_point_name)
            args = SimpleNamespace(cache="/tmp/cache")  # nosec B108 - test-only temp file, not a security concern
            return entry_point(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip

    def test_returns_zero_on_success(self):
        for case_name, command_prefix, entry_point_name in self._CACHE_COMMANDS:
            with self.subTest(command=case_name):
                result = self._run_cache_command(
                    command_prefix, entry_point_name, _make_ok_envelope()
                )
                self.assertEqual(result, 0)

    def test_returns_one_on_error(self):
        for case_name, command_prefix, entry_point_name in self._CACHE_COMMANDS:
            with self.subTest(command=case_name):
                result = self._run_cache_command(
                    command_prefix, entry_point_name, _make_error_envelope()
                )
                self.assertEqual(result, 1)


class TestRunCachePrune(unittest.TestCase):
    """Tests for run_cache_prune command."""

    @patch("mail.config_cli.commands.CachePruneProducer")
    @patch("mail.config_cli.commands.CachePruneProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_cache_prune

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(cache="/tmp/cache", days="7")  # nosec B108 - test-only temp file, not a security concern
        result = run_cache_prune(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.CachePruneProducer")
    @patch("mail.config_cli.commands.CachePruneProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_one_on_error(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_cache_prune

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(cache="/tmp/cache", days="7")  # nosec B108 - test-only temp file, not a security concern
        result = run_cache_prune(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 1)

    @patch("mail.config_cli.commands.CachePruneProducer")
    @patch("mail.config_cli.commands.CachePruneProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_passes_days_as_int(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_cache_prune

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope
        captured = []

        def capture_request(req):
            captured.append(req)
            return MagicMock()

        mock_req_consumer.side_effect = capture_request

        args = SimpleNamespace(cache="/tmp/cache", days="14")  # nosec B108 - test-only temp file, not a security concern
        run_cache_prune(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip

        # Days was passed as int(args.days)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].days, 14)
        self.assertIsInstance(captured[0].days, int)
