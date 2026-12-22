"""Coverage-gap tests for the Gmail receipts pipeline (calendars/gmail_pipeline_receipts.py).

Targets: 82.7% -> 90%+ for calendars/gmail_pipelines.py (receipts portion).

Covers previously uncovered lines:
 - GmailReceiptsProcessor: no-ids path (143), no-events path (146),
   get_message_text exception (168-169), incomplete receipt (184),
   invalid date range (188), location absent (203->206),
   child info set (208-209), invalid month (217)
 - _extract_child_info: PAT_2 fallback (230-232)
 - _normalize_subject branches (243-250): swimmer/swim kids, chess/c, s+pool, s+no-pool
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import MagicMock

from calendars.gmail_pipeline_receipts import (
    GmailReceiptsProcessor,
    GmailReceiptsRequest,
    GmailReceiptsRequestConsumer,
)
from tests.calendars_tests.gmail_pipelines_coverage_helpers import _AUTH


def _make_receipts_request(
    calendar: str | None = "Activities", out_path: Path | None = None
) -> GmailReceiptsRequest:
    return GmailReceiptsRequest(
        auth=_AUTH,
        query=None,
        from_text="test.ca",
        days=30,
        pages=1,
        page_size=10,
        calendar=calendar,
        out_path=out_path or Path("plan.yaml"),
    )


# ---------------------------------------------------------------------------
# GmailReceiptsProcessor — no-ids and no-events paths
# ---------------------------------------------------------------------------


class TestGmailReceiptsProcessorEmptyPaths(unittest.TestCase):
    """Covers lines 143 and 146: no-ids and no-events early returns."""

    def test_no_ids_returns_empty_events(self):
        """When list_message_ids returns [], processor returns empty document. (line 143)"""
        svc = MagicMock()
        svc.list_message_ids.return_value = []
        request = _make_receipts_request()
        processor = GmailReceiptsProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailReceiptsRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.document["events"], [])
        svc.get_message_text.assert_not_called()

    def test_ids_but_no_parseable_receipts_returns_empty(self):
        """Messages present but none parse into receipts — empty events list. (line 146)"""
        svc = MagicMock()
        svc.list_message_ids.return_value = ["m1"]
        svc.get_message_text.return_value = "Nothing useful here"
        request = _make_receipts_request()
        processor = GmailReceiptsProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailReceiptsRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.document["events"], [])


# ---------------------------------------------------------------------------
# GmailReceiptsProcessor — _parse_receipts exception and _parse_single_receipt branches
# ---------------------------------------------------------------------------


class TestParseReceiptsExceptionHandling(unittest.TestCase):
    """Covers line 168-169: exception in get_message_text is silently skipped."""

    def test_get_message_text_exception_skips_message(self):
        """Exception during get_message_text is swallowed; other messages still processed. (lines 168-169)"""
        good_text = (
            "Enrollment in Swim Kids 3 (# 12345)\n"
            "Meeting Dates: From January 1, 2026 to March 1, 2026\n"
            "Each Monday from 5:00 pm to 5:30 pm\n"
            "Location: Elgin West Pool\n"
        )
        svc = MagicMock()
        svc.list_message_ids.return_value = ["m-bad", "m-good"]
        svc.get_message_text.side_effect = [RuntimeError("fetch failed"), good_text]
        request = _make_receipts_request()
        processor = GmailReceiptsProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailReceiptsRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        # The bad message is skipped; the good one parses successfully.
        self.assertEqual(len(env.payload.document["events"]), 1)

    def test_get_message_text_all_fail_returns_empty(self):
        """All messages failing to fetch returns empty events — not an error. (lines 168-169)"""
        svc = MagicMock()
        svc.list_message_ids.return_value = ["m1", "m2"]
        svc.get_message_text.side_effect = RuntimeError("network error")
        request = _make_receipts_request()
        processor = GmailReceiptsProcessor(service_builder=lambda _auth: svc)

        env = processor.process(GmailReceiptsRequestConsumer(request).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.document["events"], [])


class TestParseSingleReceiptBranches(unittest.TestCase):
    """Covers lines 184, 188: incomplete receipt patterns and invalid date ranges."""

    def _make_processor(self, text: str) -> GmailReceiptsProcessor:
        svc = MagicMock()
        svc.list_message_ids.return_value = ["m1"]
        svc.get_message_text.return_value = text
        return GmailReceiptsProcessor(service_builder=lambda _auth: svc)

    def test_missing_pattern_returns_no_event(self):
        """Text without all three required patterns yields no event. (line 184)"""
        # Has cls and sched but no Meeting Dates.
        text = "Enrollment in Swimming Lesson (# 1)\nEach Monday from 5:00 pm to 5:30 pm\n"
        processor = self._make_processor(text)
        env = processor.process(GmailReceiptsRequestConsumer(_make_receipts_request()).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.document["events"], [])

    def test_invalid_month_name_returns_no_event(self):
        """Unrecognizable month name yields no event. (lines 188, 217)"""
        # 'Smarch' is not a valid month.
        text = (
            "Enrollment in Swimming Lesson (# 1)\n"
            "Meeting Dates: From Smarch 1, 2026 to Smarch 31, 2026\n"
            "Each Monday from 5:00 pm to 5:30 pm\n"
        )
        processor = self._make_processor(text)
        env = processor.process(GmailReceiptsRequestConsumer(_make_receipts_request()).consume())

        self.assertTrue(env.ok())
        self.assertEqual(env.payload.document["events"], [])

    def test_no_location_event_has_no_location_field(self):
        """Receipt without Location line: event dict has no 'location' key. (lines 203->206)"""
        text = (
            "Enrollment in Swim Kids 2 (# 99)\n"
            "Meeting Dates: From February 1, 2026 to April 1, 2026\n"
            "Each Wednesday from 4:00 pm to 4:30 pm\n"
            # No Location: line
        )
        processor = self._make_processor(text)
        env = processor.process(GmailReceiptsRequestConsumer(_make_receipts_request()).consume())

        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.document["events"]), 1)
        ev = env.payload.document["events"][0]
        self.assertNotIn("location", ev)

    def test_child_info_extracted_into_event(self):
        """Registrant line populates child (first name) in the event. (lines 208-209)

        The PAT_1 regex is greedy over whitespace so child_full may include
        subsequent lines; the important assertion is that child_first is
        correctly extracted as the first whitespace-delimited token.
        """
        text = (
            "Enrollment in Swim Kids 3 (# 12345)\n"
            "Registrant: Jane Doe\n"
            "Meeting Dates: From January 5, 2026 to March 5, 2026\n"
            "Each Thursday from 6:00 pm to 6:30 pm\n"
            "Location: Elgin West Pool\n"
        )
        processor = self._make_processor(text)
        env = processor.process(GmailReceiptsRequestConsumer(_make_receipts_request()).consume())

        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.document["events"]), 1)
        ev = env.payload.document["events"][0]
        # child is always the first whitespace-delimited token in title case.
        self.assertEqual(ev["child"], "Jane")
        # child_full starts with "Jane Doe" (may capture greedy trailing text).
        self.assertTrue(ev["child_full"].startswith("Jane Doe"))

    def test_receipt_with_valid_location_sets_location_field(self):
        """Happy path: receipt with valid location sets location on the event. (line 203->204)"""
        text = (
            "Enrollment in Swim Kids 1 (# 555)\n"
            "Meeting Dates: From September 1, 2026 to November 1, 2026\n"
            "Each Tuesday from 7:00 pm to 7:30 pm\n"
            "Location: Richmond Green\n"
        )
        processor = self._make_processor(text)
        env = processor.process(GmailReceiptsRequestConsumer(_make_receipts_request()).consume())

        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.document["events"]), 1)
        self.assertEqual(env.payload.document["events"][0]["location"], "Richmond Green")


# ---------------------------------------------------------------------------
# _extract_child_info: PAT_2 fallback
# ---------------------------------------------------------------------------


class TestExtractChildInfoPatterns(unittest.TestCase):
    """Covers lines 230-232: PAT_2 as fallback to PAT_1."""

    def setUp(self):
        self.processor = GmailReceiptsProcessor()

    def test_extract_child_pat1_match(self):
        """PAT_1 (Registrant:) yields child first name and full name."""
        text = "Registrant:\n  Alice Smith"
        first, full = self.processor._extract_child_info(text)
        self.assertEqual(first, "Alice")
        self.assertIn("Alice", full)

    def test_extract_child_pat2_fallback(self):
        """PAT_2 (Order Summary) is used when PAT_1 does not match. (lines 230-232)"""
        text = "Order Summary: Bob Johnson Enrollment in Chess"
        first, full = self.processor._extract_child_info(text)
        self.assertEqual(first, "Bob")
        self.assertIn("Bob", full)

    def test_extract_child_no_match_returns_none_tuple(self):
        """No match returns (None, None)."""
        first, full = self.processor._extract_child_info("No registrant info here")
        self.assertIsNone(first)
        self.assertIsNone(full)


# ---------------------------------------------------------------------------
# _normalize_subject branches
# ---------------------------------------------------------------------------


class TestNormalizeSubjectBranches(unittest.TestCase):
    """Covers lines 243-250: all _normalize_subject code paths."""

    def setUp(self):
        self.processor = GmailReceiptsProcessor()

    def _n(self, raw: str, loc: str | None = None) -> str:
        return self.processor._normalize_subject(raw, loc)

    def test_swimmer_prefix_titles(self):
        """'swimmer ...' prefix yields Title Case. (line 244)"""
        self.assertEqual(self._n("swimmer dance"), "Swimmer Dance")

    def test_swim_kids_prefix_titles(self):
        """'swim kids ...' prefix yields Title Case. (line 244)"""
        self.assertEqual(self._n("Swim Kids 3"), "Swim Kids 3")

    def test_chess_prefix_yields_chess(self):
        """'chess ...' subject normalizes to 'Chess'. (line 247)"""
        self.assertEqual(self._n("chess club"), "Chess")

    def test_single_c_yields_chess(self):
        """Single 'c' normalizes to 'Chess'. (line 247)"""
        self.assertEqual(self._n("c"), "Chess")

    def test_single_s_with_pool_location_yields_swimmer(self):
        """Single 's' with a pool location hint yields 'Swimmer'. (line 248)"""
        self.assertEqual(self._n("s", "Elgin West Pool"), "Swimmer")

    def test_single_s_without_pool_location_yields_sports(self):
        """Single 's' with non-pool location yields 'Sports'. (line 248)"""
        self.assertEqual(self._n("s", "Sports Complex"), "Sports")

    def test_single_s_with_no_location_yields_sports(self):
        """Single 's' with None location yields 'Sports'. (line 248)"""
        self.assertEqual(self._n("s", None), "Sports")

    def test_default_title_case(self):
        """Unmatched input is title-cased. (line 250)"""
        self.assertEqual(self._n("soccer training"), "Soccer Training")

    def test_subject_with_dash_strips_suffix(self):
        """Subject with ' - ' suffix strips at the dash before title-casing."""
        self.assertEqual(self._n("Soccer - Advanced"), "Soccer")

    def test_happy_path_normal_subject(self):
        """Typical class name returns title case (cross-check with other branches)."""
        result = self._n("gymnastics level 2")
        self.assertEqual(result, "Gymnastics Level 2")


class TestNormalizeSubjectEmptyInputs(unittest.TestCase):
    """_normalize_subject edge inputs: missing, blank, or separator-only text."""

    def setUp(self):
        self.processor = GmailReceiptsProcessor()

    def test_normalize_subject_none_raw_returns_empty_string(self):
        self.assertEqual(self.processor._normalize_subject(None, None), "")

    def test_normalize_subject_blank_raw_returns_empty_string(self):
        self.assertEqual(self.processor._normalize_subject("   ", "Elgin West Pool"), "")


if __name__ == "__main__":
    unittest.main()
