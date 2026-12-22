"""Coverage-gap tests for the Gmail mail-list and sweep-top pipelines.

Targets: 82.7% -> 90%+ for calendars/gmail_pipelines.py (mail-list and sweep-top portions).

Covers previously uncovered lines:
 - GmailMailListProcessor: no-ids (423), get_message_text exception (435)
 - GmailMailListProducer: no messages (440-442), messages listed (452-453)
 - GmailSweepTopProcessor: no-ids (492), get_message raises (504)
 - GmailSweepTopProducer: no senders (519->517), senders no out_path (527-528),
   senders with out_path (536->535, 541)
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock

from calendars.gmail_pipeline_mail_list import (
    GmailMailListProcessor,
    GmailMailListProducer,
    GmailMailListRequest,
    GmailMailListRequestConsumer,
)
from calendars.gmail_pipeline_sweep_top import (
    GmailSweepTopProcessor,
    GmailSweepTopProducer,
    GmailSweepTopRequest,
    GmailSweepTopRequestConsumer,
)
from core.pipeline import ResultEnvelope
from tests.calendars_tests.gmail_pipelines_coverage_helpers import _AUTH


def _make_mail_list_request() -> GmailMailListRequest:
    return GmailMailListRequest(
        auth=_AUTH,
        query=None,
        from_text=None,
        days=7,
        pages=1,
        page_size=10,
        inbox_only=False,
    )


def _make_sweep_top_request(top: int = 5, out_path: Path | None = None) -> GmailSweepTopRequest:
    return GmailSweepTopRequest(
        auth=_AUTH,
        query=None,
        from_text=None,
        days=10,
        pages=1,
        page_size=10,
        inbox_only=False,
        top=top,
        out_path=out_path,
    )


# ---------------------------------------------------------------------------
# GmailMailListProcessor — empty ids and fetch exception
# ---------------------------------------------------------------------------


class TestGmailMailListProcessorCoverageGaps(unittest.TestCase):
    """Covers lines 423, 435."""

    def test_no_ids_returns_empty_messages(self):
        """Empty id list returns empty messages result. (line 423)"""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = []
        request = _make_mail_list_request()
        processor = GmailMailListProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailMailListRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.messages, [])
        svc.get_message_text.assert_not_called()

    def test_get_message_text_exception_stored_as_error_snippet(self):
        """Exception during get_message_text stored as a snippet, not re-raised. (line 435)"""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1"]
        svc.get_message_text.side_effect = RuntimeError("connection reset")
        request = _make_mail_list_request()
        processor = GmailMailListProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailMailListRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.messages), 1)
        snippet = env.payload.messages[0]["snippet"]
        self.assertIn("failed to fetch", snippet)
        self.assertIn("connection reset", snippet)

    def test_happy_path_returns_snippet_from_first_line(self):
        """Happy path: first line of message text is returned as snippet."""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1"]
        svc.get_message_text.return_value = "First line\nSecond line"
        request = _make_mail_list_request()
        processor = GmailMailListProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailMailListRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.messages[0]["snippet"], "First line")


# ---------------------------------------------------------------------------
# GmailMailListProducer — output branches
# ---------------------------------------------------------------------------


class TestGmailMailListProducerBranches(unittest.TestCase):
    """Covers lines 440-442 and 452-453."""

    def _wrap(self, payload):
        return ResultEnvelope(status="success", payload=payload)

    def test_no_messages_prints_no_match(self):
        """Empty messages list prints 'No messages matched.' (lines 440-442)"""
        from calendars.gmail_pipeline_mail_list import GmailMailListResult

        payload = GmailMailListResult(messages=[])
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailMailListProducer().produce(self._wrap(payload))
        self.assertIn("No messages matched", buf.getvalue())

    def test_messages_listed_prints_each_and_count(self):
        """Non-empty messages: each is printed with id|snippet, count shown. (lines 452-453)"""
        from calendars.gmail_pipeline_mail_list import GmailMailListResult

        messages = [
            {"id": "m1", "snippet": "Hello"},
            {"id": "m2", "snippet": "World"},
        ]
        payload = GmailMailListResult(messages=messages)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailMailListProducer().produce(self._wrap(payload))
        output = buf.getvalue()
        self.assertIn("m1", output)
        self.assertIn("Hello", output)
        self.assertIn("Listed 2 Gmail message", output)


# ---------------------------------------------------------------------------
# GmailSweepTopProcessor — empty ids and sender fetch failure
# ---------------------------------------------------------------------------


class TestGmailSweepTopProcessorCoverageGaps(unittest.TestCase):
    """Covers lines 492 and 504."""

    def test_no_ids_returns_empty_top_senders(self):
        """Empty id list returns top_senders=[]. (line 492)"""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = []
        request = _make_sweep_top_request()
        processor = GmailSweepTopProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailSweepTopRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.top_senders, [])
        svc.get_message.assert_not_called()

    def test_get_message_raises_sender_counted_as_none(self):
        """get_message raising causes _extract_sender to return None, not crash. (line 504)"""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1"]
        svc.get_message.side_effect = RuntimeError("forbidden")
        request = _make_sweep_top_request()
        processor = GmailSweepTopProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailSweepTopRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        # get_message raised, so no sender is counted — top_senders is empty.
        self.assertEqual(env.payload.top_senders, [])

    def test_happy_path_sender_counted(self):
        """Happy path: get_message returns valid From header, sender is counted."""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1"]
        svc.get_message.return_value = {
            "payload": {"headers": [{"name": "From", "value": "Alice <alice@example.com>"}]}
        }
        request = _make_sweep_top_request(top=1)
        processor = GmailSweepTopProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailSweepTopRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.top_senders), 1)
        self.assertEqual(env.payload.top_senders[0][0], "alice@example.com")


# ---------------------------------------------------------------------------
# GmailSweepTopProducer — all output branches
# ---------------------------------------------------------------------------


class TestGmailSweepTopProducerBranches(unittest.TestCase):
    """Covers lines 519->517, 527-528, 536->535, 541."""

    def _wrap(self, payload):
        return ResultEnvelope(status="success", payload=payload)

    def test_no_senders_prints_no_stats(self):
        """Empty top_senders prints 'No sender stats available.' (lines 519->517)"""
        from calendars.gmail_pipeline_sweep_top import GmailSweepTopResult

        payload = GmailSweepTopResult(top_senders=[], freq_days=7, inbox_only=False, out_path=None)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailSweepTopProducer().produce(self._wrap(payload))
        self.assertIn("No sender stats available", buf.getvalue())

    def test_senders_without_out_path_prints_per_sender(self):
        """Senders present, no out_path: each sender and count is printed. (lines 527-528)"""
        from calendars.gmail_pipeline_sweep_top import GmailSweepTopResult

        payload = GmailSweepTopResult(
            top_senders=[("alice@example.com", 5), ("bob@example.com", 3)],
            freq_days=30,
            inbox_only=True,
            out_path=None,
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailSweepTopProducer().produce(self._wrap(payload))
        output = buf.getvalue()
        self.assertIn("alice@example.com", output)
        self.assertIn("bob@example.com", output)
        self.assertIn("5", output)
        self.assertIn("Top 2 sender", output)

    def test_senders_with_out_path_writes_yaml_filters(self):
        """Senders + out_path: YAML filter file is written. (lines 536->535, 541)"""
        from calendars.gmail_pipeline_sweep_top import GmailSweepTopResult

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "filters.yaml"
            payload = GmailSweepTopResult(
                top_senders=[("spam@example.com", 10)],
                freq_days=7,
                inbox_only=False,
                out_path=out,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                GmailSweepTopProducer().produce(self._wrap(payload))
            self.assertTrue(out.exists())
            output = buf.getvalue()
            self.assertIn(str(out), output)
            # The written YAML should contain filter entries for the sender.
            content = out.read_text()
            self.assertIn("spam@example.com", content)

    def test_senders_with_out_path_output_includes_sender_lines(self):
        """With out_path, sender summary is printed before YAML is written."""
        from calendars.gmail_pipeline_sweep_top import GmailSweepTopResult

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.yaml"
            payload = GmailSweepTopResult(
                top_senders=[("news@example.com", 8)],
                freq_days=14,
                inbox_only=True,
                out_path=out,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                GmailSweepTopProducer().produce(self._wrap(payload))
            self.assertIn("news@example.com", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
