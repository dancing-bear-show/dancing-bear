"""Config inspect/derive/optimize/audit command tests.

Tests for mail/config_cli/commands.py command functions.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.mail_tests.config_cli_helpers import _make_error_envelope, _make_ok_envelope


class TestRunConfigInspect(unittest.TestCase):
    """Tests for run_config_inspect command."""

    @patch("mail.config_cli.commands.ConfigInspectProducer")
    @patch("mail.config_cli.commands.ConfigInspectProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_inspect

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(path="/tmp/creds.ini", section=None, only_mail=False)  # nosec B108 - test-only temp file, not a security concern
        result = run_config_inspect(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.ConfigInspectProducer")
    @patch("mail.config_cli.commands.ConfigInspectProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_two_when_not_found(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_inspect

        envelope = _make_error_envelope(message="Config file not found")
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(path="/nonexistent.ini", section=None, only_mail=False)
        result = run_config_inspect(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 2)

    @patch("mail.config_cli.commands.ConfigInspectProducer")
    @patch("mail.config_cli.commands.ConfigInspectProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_three_on_read_failure(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_inspect

        envelope = _make_error_envelope(message="Failed to read config")
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(path="/bad.ini", section=None, only_mail=False)
        result = run_config_inspect(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 3)

    @patch("mail.config_cli.commands.ConfigInspectProducer")
    @patch("mail.config_cli.commands.ConfigInspectProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_two_when_section_not_found(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        """Section not found messages contain 'not found', so they return 2 per the if-chain."""
        from mail.config_cli.commands import run_config_inspect

        envelope = _make_error_envelope(message="Section not found: [x]")
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(path="/c.ini", section="nonexistent", only_mail=False)
        result = run_config_inspect(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        # "Section not found" contains "not found" which is checked first -> returns 2
        self.assertEqual(result, 2)

    @patch("mail.config_cli.commands.ConfigInspectProducer")
    @patch("mail.config_cli.commands.ConfigInspectProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_one_on_generic_error(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_inspect

        envelope = _make_error_envelope(message="Something went wrong")
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(path="/c.ini", section=None, only_mail=False)
        result = run_config_inspect(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 1)


class TestRunConfigDeriveLabels(unittest.TestCase):
    """Tests for run_config_derive_labels command."""

    @patch("mail.config_cli.commands.DeriveLabelsProducer")
    @patch("mail.config_cli.commands.DeriveLabelsProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_derive_labels

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml", out_gmail="/gmail.yaml", out_outlook="/outlook.yaml"
        )
        result = run_config_derive_labels(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.DeriveLabelsProducer")
    @patch("mail.config_cli.commands.DeriveLabelsProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_two_on_error(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_config_derive_labels

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml", out_gmail="/gmail.yaml", out_outlook="/outlook.yaml"
        )
        result = run_config_derive_labels(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 2)

    @patch("mail.config_cli.commands.DeriveLabelsProducer")
    @patch("mail.config_cli.commands.DeriveLabelsProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_none_in_path_uses_empty_string(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_derive_labels

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        # No in_path attribute set
        args = SimpleNamespace(out_gmail="/g.yaml", out_outlook="/o.yaml")
        run_config_derive_labels(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip

        # Should not raise; in_path defaults to ""
        mock_req_consumer.assert_called_once()
        req_arg = mock_req_consumer.call_args[0][0]
        self.assertEqual(req_arg.in_path, "")


class TestRunConfigDeriveFilters(unittest.TestCase):
    """Tests for run_config_derive_filters command."""

    @patch("mail.config_cli.commands.DeriveFiltersProducer")
    @patch("mail.config_cli.commands.DeriveFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_derive_filters

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml",
            out_gmail="/gmail.yaml",
            out_outlook="/outlook.yaml",
            outlook_archive_on_remove_inbox=False,
            outlook_move_to_folders=True,
        )
        result = run_config_derive_filters(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.DeriveFiltersProducer")
    @patch("mail.config_cli.commands.DeriveFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_two_on_error(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_config_derive_filters

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml",
            out_gmail="/gmail.yaml",
            out_outlook="/outlook.yaml",
            outlook_archive_on_remove_inbox=False,
            outlook_move_to_folders=True,
        )
        result = run_config_derive_filters(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 2)


class TestRunConfigOptimizeFilters(unittest.TestCase):
    """Tests for run_config_optimize_filters command."""

    @patch("mail.config_cli.commands.OptimizeFiltersProducer")
    @patch("mail.config_cli.commands.OptimizeFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_optimize_filters

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml", out="/out.yaml", merge_threshold=2, preview=False
        )
        result = run_config_optimize_filters(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.OptimizeFiltersProducer")
    @patch("mail.config_cli.commands.OptimizeFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_two_on_error(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_config_optimize_filters

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml", out="/out.yaml", merge_threshold=2, preview=False
        )
        result = run_config_optimize_filters(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 2)


class TestRunConfigAuditFilters(unittest.TestCase):
    """Tests for run_config_audit_filters command."""

    @patch("mail.config_cli.commands.AuditFiltersProducer")
    @patch("mail.config_cli.commands.AuditFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_zero_on_success(
        self, mock_req_consumer, mock_processor_cls, mock_producer_cls
    ):
        from mail.config_cli.commands import run_config_audit_filters

        envelope = _make_ok_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml", export_path="/export.yaml", preview_missing=False
        )
        result = run_config_audit_filters(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 0)

    @patch("mail.config_cli.commands.AuditFiltersProducer")
    @patch("mail.config_cli.commands.AuditFiltersProcessor")
    @patch("mail.config_cli.commands.RequestConsumer")
    def test_returns_one_on_error(self, mock_req_consumer, mock_processor_cls, mock_producer_cls):
        from mail.config_cli.commands import run_config_audit_filters

        envelope = _make_error_envelope()
        mock_processor_cls.return_value.process.return_value = envelope

        args = SimpleNamespace(
            in_path="/in.yaml", export_path="/export.yaml", preview_missing=False
        )
        result = run_config_audit_filters(args)  # NOSONAR - SimpleNamespace is duck-type compatible with argparse.Namespace  # fmt: skip
        self.assertEqual(result, 1)
