"""Coverage-gap tests for the Gmail scan-classes pipeline (calendars/gmail_pipeline_scan_classes.py).

Targets: 82.7% -> 90%+ for calendars/gmail_pipelines.py (scan-classes portion).

Covers previously uncovered lines:
 - GmailScanClassesProcessor: no-ids (319), get_message_text exception (324-325),
   no events found (329), events found (336), meta subject/location/range (353, 357, 375-381)
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock

from calendars.gmail_pipeline_scan_classes import (
    GmailScanClassesProcessor,
    GmailScanClassesProducer,
    GmailScanClassesRequest,
    GmailScanClassesRequestConsumer,
)
from core.pipeline import ResultEnvelope
from tests.calendars_tests.gmail_pipelines_coverage_helpers import _AUTH


def _make_classes_request(
    out_path: Path | None = None, calendar: str | None = None
) -> GmailScanClassesRequest:
    return GmailScanClassesRequest(
        auth=_AUTH,
        from_text=None,
        query=None,
        days=30,
        pages=1,
        page_size=10,
        inbox_only=False,
        calendar=calendar,
        out_path=out_path,
    )


# ---------------------------------------------------------------------------
# GmailScanClassesProcessor — coverage gaps
# ---------------------------------------------------------------------------


class TestGmailScanClassesProcessorCoverageGaps(unittest.TestCase):
    """Covers lines 319, 324-325, 329, 336."""

    def test_no_ids_returns_empty_result(self):
        """Empty id list returns result with 0 events and 0 message_count. (line 319)"""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = []
        request = _make_classes_request()
        processor = GmailScanClassesProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailScanClassesRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.events, [])
        self.assertEqual(env.payload.message_count, 0)
        svc.get_message_text.assert_not_called()

    def test_get_message_text_exception_skips_message(self):
        """Exception during get_message_text is skipped; remaining messages process. (lines 324-325)"""
        good = "Student: Avery Example Schedule: lesson Monday from 5:00 pm to 5:30 pm"
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m-bad", "m-good"]
        svc.get_message_text.side_effect = [RuntimeError("timeout"), good]
        request = _make_classes_request()
        processor = GmailScanClassesProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailScanClassesRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.events), 1)

    def test_ids_present_but_no_schedule_lines_found(self):
        """Messages parsed but no schedule regex matches -> empty events, message_count>0. (line 329)"""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1"]
        svc.get_message_text.return_value = "Nothing schedule-like here"
        request = _make_classes_request()
        processor = GmailScanClassesProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailScanClassesRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.events, [])
        self.assertEqual(env.payload.message_count, 1)

    def test_happy_path_events_found(self):
        """Schedule text parsed -> non-empty events, message_count matches. (line 336)"""
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1", "m2"]
        svc.get_message_text.side_effect = [
            "Student: Avery Example Schedule: lesson Monday from 5:00 pm to 5:30 pm",
            "Tuesday from 6:00 pm to 6:30 pm",
        ]
        request = _make_classes_request()
        processor = GmailScanClassesProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailScanClassesRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertGreater(len(env.payload.events), 0)
        self.assertEqual(env.payload.message_count, 2)


# ---------------------------------------------------------------------------
# GmailScanClassesProcessor._extract_events — meta field branches
# ---------------------------------------------------------------------------


class TestExtractEventsMetaBranches(unittest.TestCase):
    """Covers lines 353, 357, 375-381: meta subject/location/range propagated into events."""

    def setUp(self):
        self.processor = GmailScanClassesProcessor()

    def test_meta_subject_overrides_default(self):
        """When infer_meta returns a subject, it replaces 'Class'. (line 353)

        CLASS_PAT matches patterns like 'swimmer 2a', 'swim kids 3', 'preschool a'.
        Use a known pattern to guarantee meta['subject'] is populated.
        """
        text = "Student: Avery Example\nSchedule: Swimmer 2A\nMonday from 5:00 pm to 5:30 pm"
        events = self.processor._extract_events(text, None)
        self.assertGreater(len(events), 0)
        # subject must have been overridden from 'Class' to the detected class name
        self.assertNotEqual(events[0]["subject"], "Class")
        self.assertIn("Swimmer", events[0]["subject"])

    def test_meta_location_propagated(self):
        """When infer_meta returns a location, it is set on the event. (line 357)

        The location_infer function reads the LOC_LABEL_PAT from the text.
        The exact string captured may vary with how html_to_text joins lines,
        so we assert the location key is present and starts with the venue name.
        """
        text = (
            "Student: Avery Example\nSchedule: lesson\n"
            "Location: Elgin West\nWednesday from 3:00 pm to 4:00 pm"
        )
        events = self.processor._extract_events(text, None)
        self.assertGreater(len(events), 0)
        self.assertIn("location", events[0])
        self.assertIn("Elgin West", events[0]["location"])

    def test_meta_range_merged_into_event(self):
        """When infer_meta returns a range, it is merged into the event. (lines 375-381)

        The range pattern matches 'From <Month> <D>, <Y> to <Month> <D>, <Y>'.
        """
        text = (
            "Student: Avery Example\nSchedule: lesson\n"
            "From January 1, 2026 to March 1, 2026\n"
            "Tuesday from 4:00 pm to 5:00 pm"
        )
        events = self.processor._extract_events(text, "cal")
        self.assertGreater(len(events), 0)
        # range must have been merged in
        ev = events[0]
        self.assertIn("range", ev)
        self.assertEqual(ev["range"]["start_date"], "2026-01-01")
        self.assertEqual(ev["range"]["until"], "2026-03-01")

    def test_html_to_text_strips_tags(self):
        """_html_to_text removes HTML tags before regex matching."""
        html = (
            "<p>Student: Avery Example</p><p>Schedule: lesson</p>"
            "<p>Monday from 5:00 pm to 5:30 pm</p>"
        )
        events = self.processor._extract_events(html, None)
        self.assertGreater(len(events), 0)

    def test_no_schedule_line_returns_empty(self):
        """Message with no day-time pattern returns empty list."""
        events = self.processor._extract_events("No schedule here", None)
        self.assertEqual(events, [])


# ---------------------------------------------------------------------------
# GmailScanClassesProducer — output branches
# ---------------------------------------------------------------------------


class TestGmailScanClassesProducerBranches(unittest.TestCase):
    """Producer output branches for various result states."""

    def _wrap(self, payload):
        return ResultEnvelope(status="success", payload=payload)

    def test_no_events_no_messages_prints_no_matching(self):
        """Zero events and zero messages: 'No matching messages found.' output."""
        from calendars.gmail_pipeline_scan_classes import GmailScanClassesResult

        payload = GmailScanClassesResult(events=[], message_count=0, out_path=None)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailScanClassesProducer().produce(self._wrap(payload))
        self.assertIn("No matching messages found", buf.getvalue())

    def test_no_events_with_messages_prints_no_schedule_lines(self):
        """Zero events but some messages scanned: 'No schedule-like lines' output."""
        from calendars.gmail_pipeline_scan_classes import GmailScanClassesResult

        payload = GmailScanClassesResult(events=[], message_count=3, out_path=None)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailScanClassesProducer().produce(self._wrap(payload))
        self.assertIn("No schedule-like lines", buf.getvalue())
        # Also prints the --out hint since no out_path
        self.assertIn("--out", buf.getvalue())

    def test_events_without_out_path_prints_per_event_lines(self):
        """Events present, no out_path: prints per-event byday/time lines."""
        from calendars.gmail_pipeline_scan_classes import GmailScanClassesResult

        events = [
            {"byday": ["MO"], "start_time": "17:00", "end_time": "17:30", "calendar": "Sports"},
        ]
        payload = GmailScanClassesResult(events=events, message_count=1, out_path=None)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailScanClassesProducer().produce(self._wrap(payload))
        output = buf.getvalue()
        self.assertIn("MO", output)
        self.assertIn("17:00", output)

    def test_events_with_out_path_writes_yaml_and_prints(self):
        """Events present, out_path set: YAML is written and path is printed."""
        from calendars.gmail_pipeline_scan_classes import GmailScanClassesResult

        events = [{"byday": ["TU"], "start_time": "18:00", "end_time": "18:30", "calendar": None}]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "classes.yaml"
            payload = GmailScanClassesResult(events=events, message_count=1, out_path=out)
            buf = io.StringIO()
            with redirect_stdout(buf):
                GmailScanClassesProducer().produce(self._wrap(payload))
            self.assertTrue(out.exists())
            self.assertIn(str(out), buf.getvalue())


if __name__ == "__main__":
    unittest.main()
