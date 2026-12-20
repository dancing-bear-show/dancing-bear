"""Tests for mail/outlook/producers.py: calendar add producers."""

import unittest
from io import StringIO

from core.pipeline import ResultEnvelope
from mail.outlook.processors_calendar import (
    OutlookCalendarAddFromConfigResult,
    OutlookCalendarAddRecurringResult,
    OutlookCalendarAddResult,
)
from mail.outlook.producers import (
    OutlookCalendarAddFromConfigProducer,
    OutlookCalendarAddProducer,
    OutlookCalendarAddRecurringProducer,
)
from tests.fixtures import capture_stdout
from tests.mail_tests.outlook.producers_helpers import _writer


class TestOutlookCalendarAddProducer(unittest.TestCase):
    """Tests for OutlookCalendarAddProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookCalendarAddResult(event_id="evt-123", subject="Meeting"),
        )
        producer = OutlookCalendarAddProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Created event", buf.getvalue())
        self.assertIn("evt-123", buf.getvalue())
        self.assertIn("Meeting", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to create event."),
            ("error key", {"error": "Calendar not found"}, "Calendar not found"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookCalendarAddProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookCalendarAddProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to create event.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookCalendarAddProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookCalendarAddResult(event_id="e1", subject="S"),
            )
        )
        self.assertNotIn("Failed to create event", buf.getvalue())


class TestOutlookCalendarAddRecurringProducer(unittest.TestCase):
    """Tests for OutlookCalendarAddRecurringProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookCalendarAddRecurringResult(event_id="series-abc", subject="Standup"),
        )
        producer = OutlookCalendarAddRecurringProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Created recurring series", buf.getvalue())
        self.assertIn("series-abc", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to create recurring event."),
            ("error key", {"error": "Recurrence invalid"}, "Recurrence invalid"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookCalendarAddRecurringProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookCalendarAddRecurringProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to create recurring event.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookCalendarAddRecurringProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookCalendarAddRecurringResult(event_id="e1", subject="S"),
            )
        )
        self.assertNotIn("Failed to create recurring event", buf.getvalue())


class TestOutlookCalendarAddFromConfigProducer(unittest.TestCase):
    """Tests for OutlookCalendarAddFromConfigProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookCalendarAddFromConfigResult(created=5),
        )
        producer = OutlookCalendarAddFromConfigProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Created 5 events", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to add events from config."),
            ("error key", {"error": "Config invalid"}, "Config invalid"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookCalendarAddFromConfigProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookCalendarAddFromConfigProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to add events from config.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookCalendarAddFromConfigProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookCalendarAddFromConfigResult(created=0),
            )
        )
        self.assertNotIn("Failed to add events from config", buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
