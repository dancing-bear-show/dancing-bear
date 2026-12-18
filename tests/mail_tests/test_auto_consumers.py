"""Tests for mail/auto/consumers.py consumer pipeline classes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mail.auto.consumers import (
    AutoApplyConsumer,
    AutoApplyPayload,
    AutoProposeConsumer,
    AutoProposePayload,
    AutoSummaryConsumer,
    AutoSummaryPayload,
)
from core.cli_errors import CLIError, ExitCode
from tests.fixtures import TempDirMixin
from tests.mail_tests.fixtures import make_mock_mail_context


class TestAutoProposeConsumer(unittest.TestCase):
    """Tests for AutoProposeConsumer."""

    def _make_context(self):
        return make_mock_mail_context()

    def test_consume_returns_auto_propose_payload(self):
        ctx = self._make_context()
        out_path = Path("/tmp/proposal.json")  # nosec B108 - test-only path
        consumer = AutoProposeConsumer(
            context=ctx,
            out_path=out_path,
            days=7,
            pages=5,
        )
        payload = consumer.consume()
        self.assertIsInstance(payload, AutoProposePayload)

    def test_consume_sets_context(self):
        ctx = self._make_context()
        consumer = AutoProposeConsumer(
            context=ctx,
            out_path=Path("/tmp/proposal.json"),  # nosec B108 - test-only path
            days=7,
            pages=5,
        )
        payload = consumer.consume()
        self.assertIs(payload.context, ctx)

    def test_consume_sets_out_path(self):
        ctx = self._make_context()
        out_path = Path("/tmp/my_proposal.json")  # nosec B108 - test-only path
        consumer = AutoProposeConsumer(context=ctx, out_path=out_path, days=3, pages=2)
        payload = consumer.consume()
        self.assertEqual(payload.out_path, out_path)

    def test_consume_sets_days_and_pages(self):
        ctx = self._make_context()
        consumer = AutoProposeConsumer(
            context=ctx,
            out_path=Path("/tmp/p.json"),  # nosec B108 - test-only path
            days=14,
            pages=10,
        )
        payload = consumer.consume()
        self.assertEqual(payload.days, 14)
        self.assertEqual(payload.pages, 10)

    def test_consume_forwards_kwargs(self):
        ctx = self._make_context()
        protect = ["boss@example.com"]
        consumer = AutoProposeConsumer(
            context=ctx,
            out_path=Path("/tmp/p.json"),  # nosec B108 - test-only path
            days=7,
            pages=5,
            protect=protect,
            dry_run=True,
            log_path="logs/test.jsonl",
        )
        payload = consumer.consume()
        self.assertEqual(payload.protect, protect)
        self.assertTrue(payload.dry_run)
        self.assertEqual(payload.log_path, "logs/test.jsonl")

    def test_consume_uses_payload_defaults(self):
        ctx = self._make_context()
        consumer = AutoProposeConsumer(
            context=ctx,
            out_path=Path("/tmp/p.json"),  # nosec B108 - test-only path
            days=7,
            pages=5,
        )
        payload = consumer.consume()
        self.assertEqual(payload.protect, [])
        self.assertFalse(payload.dry_run)
        self.assertEqual(payload.log_path, "logs/auto_runs.jsonl")


class TestAutoSummaryConsumer(unittest.TestCase):
    """Tests for AutoSummaryConsumer."""

    def _write_proposal(self, data: dict) -> Path:
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, tmp)
        tmp.close()
        path = Path(tmp.name)
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def test_consume_returns_auto_summary_payload(self):
        proposal = {"messages": [{"id": "m1", "reasons": ["list"]}]}
        path = self._write_proposal(proposal)
        consumer = AutoSummaryConsumer(proposal_path=path)
        payload = consumer.consume()
        self.assertIsInstance(payload, AutoSummaryPayload)

    def test_consume_reads_proposal_from_file(self):
        proposal = {"messages": [{"id": "m1"}, {"id": "m2"}]}
        path = self._write_proposal(proposal)
        consumer = AutoSummaryConsumer(proposal_path=path)
        payload = consumer.consume()
        self.assertEqual(payload.proposal, proposal)

    def test_consume_reads_empty_proposal(self):
        proposal = {"messages": []}
        path = self._write_proposal(proposal)
        consumer = AutoSummaryConsumer(proposal_path=path)
        payload = consumer.consume()
        self.assertEqual(payload.proposal["messages"], [])

    def test_consume_stores_path_on_init(self):
        path = Path("/tmp/unused.json")  # nosec B108 - test-only path
        consumer = AutoSummaryConsumer(proposal_path=path)
        self.assertEqual(consumer._proposal_path, path)


class TestAutoApplyConsumer(unittest.TestCase):
    """Tests for AutoApplyConsumer."""

    def _make_context(self):
        return make_mock_mail_context()

    def _write_proposal(self, data: dict) -> Path:
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, tmp)
        tmp.close()
        path = Path(tmp.name)
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def test_consume_returns_auto_apply_payload(self):
        ctx = self._make_context()
        proposal = {"messages": [{"id": "m1", "add": ["Lists/Newsletters"], "remove": ["INBOX"]}]}
        path = self._write_proposal(proposal)
        consumer = AutoApplyConsumer(context=ctx, proposal_path=path)
        payload = consumer.consume()
        self.assertIsInstance(payload, AutoApplyPayload)

    def test_consume_sets_context(self):
        ctx = self._make_context()
        proposal = {"messages": []}
        path = self._write_proposal(proposal)
        consumer = AutoApplyConsumer(context=ctx, proposal_path=path)
        payload = consumer.consume()
        self.assertIs(payload.context, ctx)

    def test_consume_reads_proposal_from_file(self):
        ctx = self._make_context()
        proposal = {"messages": [{"id": "m1"}, {"id": "m2"}]}
        path = self._write_proposal(proposal)
        consumer = AutoApplyConsumer(context=ctx, proposal_path=path)
        payload = consumer.consume()
        self.assertEqual(payload.proposal, proposal)

    def test_consume_forwards_kwargs(self):
        ctx = self._make_context()
        proposal = {"messages": []}
        path = self._write_proposal(proposal)
        consumer = AutoApplyConsumer(
            context=ctx,
            proposal_path=path,
            cutoff_days=30,
            batch_size=100,
            dry_run=True,
            log_path="logs/custom.jsonl",
        )
        payload = consumer.consume()
        self.assertEqual(payload.cutoff_days, 30)
        self.assertEqual(payload.batch_size, 100)
        self.assertTrue(payload.dry_run)
        self.assertEqual(payload.log_path, "logs/custom.jsonl")

    def test_consume_uses_payload_defaults(self):
        ctx = self._make_context()
        proposal = {"messages": []}
        path = self._write_proposal(proposal)
        consumer = AutoApplyConsumer(context=ctx, proposal_path=path)
        payload = consumer.consume()
        self.assertIsNone(payload.cutoff_days)
        self.assertEqual(payload.batch_size, 500)
        self.assertFalse(payload.dry_run)
        self.assertEqual(payload.log_path, "logs/auto_runs.jsonl")

    def test_consume_stores_context_and_path_on_init(self):
        ctx = self._make_context()
        path = Path("/tmp/unused.json")  # nosec B108 - test-only path
        consumer = AutoApplyConsumer(context=ctx, proposal_path=path)
        self.assertIs(consumer._context, ctx)
        self.assertEqual(consumer._proposal_path, path)


class TestAutoConsumersSadPaths(TempDirMixin, unittest.TestCase):
    """Failure modes of the auto consumers' consume()."""

    def _path(self, name: str, text: str | None = None) -> Path:
        path = Path(self.tmpdir) / name
        if text is not None:
            path.write_text(text, encoding="utf-8")
        return path

    def test_propose_consume_missing_required_kwargs_raises_type_error(self):
        consumer = AutoProposeConsumer(make_mock_mail_context(), days=7)
        with self.assertRaisesRegex(TypeError, "out_path"):
            consumer.consume()

    def test_propose_consume_unknown_kwarg_raises_type_error(self):
        consumer = AutoProposeConsumer(
            make_mock_mail_context(), out_path=Path("p.json"), days=7, pages=1, bogus=True
        )
        with self.assertRaisesRegex(TypeError, "bogus"):
            consumer.consume()

    def test_summary_consume_missing_file_raises_not_found(self):
        consumer = AutoSummaryConsumer(self._path("missing.json"))
        with self.assertRaises(CLIError) as cm:
            consumer.consume()
        self.assertEqual(cm.exception.code, ExitCode.NOT_FOUND)
        self.assertIn("missing.json", str(cm.exception))

    def test_summary_consume_invalid_json_raises_error(self):
        consumer = AutoSummaryConsumer(self._path("bad.json", "{not json"))
        with self.assertRaises(CLIError) as cm:
            consumer.consume()
        self.assertEqual(cm.exception.code, ExitCode.ERROR)
        self.assertIn("Invalid JSON", str(cm.exception))

    def test_apply_consume_missing_file_raises_not_found(self):
        consumer = AutoApplyConsumer(make_mock_mail_context(), self._path("missing.json"))
        with self.assertRaises(CLIError) as cm:
            consumer.consume()
        self.assertEqual(cm.exception.code, ExitCode.NOT_FOUND)
        self.assertIn("missing.json", str(cm.exception))

    def test_apply_consume_invalid_json_raises_error(self):
        consumer = AutoApplyConsumer(make_mock_mail_context(), self._path("bad.json", "{not json"))
        with self.assertRaises(CLIError) as cm:
            consumer.consume()
        self.assertEqual(cm.exception.code, ExitCode.ERROR)
        self.assertIn("Invalid JSON", str(cm.exception))

    def test_apply_consume_unknown_kwarg_raises_type_error(self):
        path = self._path("ok.json", '{"messages": []}')
        consumer = AutoApplyConsumer(make_mock_mail_context(), path, bogus=1)
        with self.assertRaisesRegex(TypeError, "bogus"):
            consumer.consume()


if __name__ == "__main__":
    unittest.main()
