"""Tests for supported recurrence patterns, all-day detection, and timezone fallback.

Unit tests for the Outlook export-plan pipeline (export.py)."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import MagicMock

from tests.calendars_tests.outlook_export_helpers import (
    DOCTOR_ONEOFF,
)


class TestSupportedPatternsAndRangeTypes(unittest.TestCase):
    """The supported-but-unasserted paths.

    absoluteMonthly is in _SUPPORTED_PATTERNS and noEnd is a real range branch,
    but neither was ever the target of an assertion — they only appeared as
    incidental fixture data. An unasserted supported path is where a silent
    wrong export hides: it does not raise, so nothing fails.
    """

    def _run_master(self, master, occurrence_subject="X"):
        from calendars.outlook_pipelines.export import (
            OutlookExportProcessor,
            OutlookExportRequest,
        )

        occ = {
            "type": "occurrence",
            "subject": occurrence_subject,
            "seriesMasterId": "m1",
            "start": {"dateTime": "2026-01-06T10:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-06T11:00:00", "timeZone": "America/Toronto"},
            "location": {},
        }
        svc = MagicMock()
        svc.list_events_in_range.return_value = [occ]
        svc.get_mailbox_timezone.return_value = "America/Toronto"
        svc.get_event.side_effect = lambda _id: master
        request = OutlookExportRequest(
            service=svc,
            calendar=None,
            from_date="2026-01-01",
            to_date="2026-12-31",
            out_path=None,
            dry_run=False,
            verbose=False,
        )
        envelope = OutlookExportProcessor().process(request)
        self.assertTrue(envelope.ok())
        return envelope.payload

    def test_absolute_monthly_reverses_to_repeat_monthly(self):
        """absoluteMonthly is supported and must export as repeat: monthly."""
        master = {
            "type": "seriesMaster",
            "subject": "Rent",
            "start": {"dateTime": "2026-01-01T09:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-01T09:30:00", "timeZone": "America/Toronto"},
            "location": {},
            "recurrence": {
                "pattern": {"type": "absoluteMonthly", "interval": 1, "dayOfMonth": 1},
                "range": {"type": "endDate", "startDate": "2026-01-01", "endDate": "2026-12-01"},
            },
        }
        result = self._run_master(master, "Rent")
        self.assertEqual(result.skipped, [])
        self.assertEqual(result.event_count, 1)
        ev = result.events[0]
        self.assertEqual(ev["repeat"], "monthly")
        self.assertEqual(ev["start_time"], "09:00")
        self.assertEqual(ev["range"], {"start_date": "2026-01-01", "until": "2026-12-01"})
        # A monthly series has no byday, and interval 1 is omitted.
        self.assertNotIn("byday", ev)
        self.assertNotIn("interval", ev)

    def test_no_end_range_emits_start_date_only(self):
        """noEnd must emit start_date with neither 'until' nor 'count'.

        Inventing either would fabricate an end for a series that has none.
        """
        master = {
            "type": "seriesMaster",
            "subject": "Standup",
            "start": {"dateTime": "2026-01-06T09:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-06T09:15:00", "timeZone": "America/Toronto"},
            "location": {},
            "recurrence": {
                "pattern": {"type": "weekly", "daysOfWeek": ["monday"], "interval": 1},
                "range": {"type": "noEnd", "startDate": "2026-01-06"},
            },
        }
        result = self._run_master(master, "Standup")
        ev = result.events[0]
        self.assertEqual(ev["range"], {"start_date": "2026-01-06"})
        self.assertNotIn("until", ev["range"])
        self.assertNotIn("count", ev)


class TestAllDayDetection(unittest.TestCase):
    """isAllDay events must not be misclassified as timed.

    Graph's /calendarView returns all-day events as isAllDay=True alongside a
    normal dateTime block — which is also what this repo's own write path emits
    (core/outlook/calendar.py:254). Detecting only the date-only shape meant
    every all-day event created by add-from-config round-tripped back as a
    timed event, silently losing its all-day nature.
    """

    def _run(self, events):
        from calendars.outlook_pipelines.export import (
            OutlookExportProcessor,
            OutlookExportRequest,
        )

        svc = MagicMock()
        svc.list_events_in_range.return_value = events
        svc.get_mailbox_timezone.return_value = "America/Toronto"
        svc.get_event.side_effect = lambda _id: None
        request = OutlookExportRequest(
            service=svc,
            calendar=None,
            from_date="2026-05-01",
            to_date="2026-05-31",
            out_path=None,
            dry_run=False,
            verbose=False,
        )
        envelope = OutlookExportProcessor().process(request)
        self.assertTrue(envelope.ok())
        return envelope.payload

    def test_is_all_day_true_for_isallday_flag_with_datetime(self):
        from calendars.outlook_pipelines.export import _is_all_day

        ev = {
            "isAllDay": True,
            "start": {"dateTime": "2026-05-18T00:00:00", "timeZone": "America/Toronto"},
        }
        self.assertTrue(_is_all_day(ev))

    def test_isallday_event_exports_dates_not_times(self):
        """The Graph shape this repo itself writes must export as all-day."""
        result = self._run(
            [
                {
                    "type": "singleInstance",
                    "isAllDay": True,
                    "subject": "Holiday",
                    "start": {"dateTime": "2026-05-18T00:00:00", "timeZone": "America/Toronto"},
                    "end": {"dateTime": "2026-05-19T00:00:00", "timeZone": "America/Toronto"},
                    "location": {},
                }
            ]
        )
        self.assertEqual(result.event_count, 1)
        ev = result.events[0]
        self.assertEqual(ev["start"], "2026-05-18")
        self.assertEqual(ev["end"], "2026-05-19")
        # All-day events carry no clock time and no timezone.
        self.assertNotIn("start_time", ev)
        self.assertNotIn("end_time", ev)
        self.assertNotIn("tz", ev)

    def test_date_only_all_day_still_works(self):
        """The original date-only shape must keep working."""
        result = self._run(
            [
                {
                    "type": "singleInstance",
                    "subject": "Holiday",
                    "start": {"date": "2026-05-18"},
                    "end": {"date": "2026-05-18"},
                    "location": {},
                }
            ]
        )
        ev = result.events[0]
        self.assertEqual(ev["start"], "2026-05-18")
        self.assertNotIn("tz", ev)

    def test_timed_event_unaffected(self):
        """An ordinary timed event must NOT be treated as all-day."""
        result = self._run([DOCTOR_ONEOFF])
        ev = result.events[0]
        self.assertEqual(ev["start"], "2026-03-10T09:00:00")
        self.assertEqual(ev["tz"], "America/Toronto")


class TestResolveTzFallbackChain(unittest.TestCase):
    """GAP 3 — _resolve_tz fallback chain: event tz → mailbox tz → hardcoded fallback."""

    def _make_start_block(self, tz: str | None) -> dict[str, Any]:
        block: dict[str, Any] = {"dateTime": "2026-05-01T10:00:00"}
        if tz is not None:
            block["timeZone"] = tz
        return block

    def test_resolve_tz_uses_event_tz_when_present(self):
        """(a) timeZone in start block → returned as-is; get_mailbox_timezone never called."""
        from calendars.outlook_pipelines.export import _resolve_tz

        svc = MagicMock()
        start = self._make_start_block("Pacific/Auckland")

        tz, source = _resolve_tz(start, svc)

        self.assertEqual(tz, "Pacific/Auckland")
        self.assertEqual(source, "event")
        svc.get_mailbox_timezone.assert_not_called()

    def test_resolve_tz_falls_back_to_mailbox_tz_when_event_tz_absent(self):
        """(b) timeZone absent → svc.get_mailbox_timezone() value is returned."""
        from calendars.outlook_pipelines.export import _resolve_tz

        svc = MagicMock()
        svc.get_mailbox_timezone.return_value = "Europe/London"
        start = self._make_start_block(None)  # no timeZone key

        tz, source = _resolve_tz(start, svc)

        self.assertEqual(tz, "Europe/London")
        self.assertEqual(source, "mailbox")
        svc.get_mailbox_timezone.assert_called_once()

    def test_resolve_tz_falls_back_to_mailbox_tz_when_event_tz_empty(self):
        """(b) timeZone present but empty string → treated same as absent."""
        from calendars.outlook_pipelines.export import _resolve_tz

        svc = MagicMock()
        svc.get_mailbox_timezone.return_value = "Europe/London"
        start = {"dateTime": "2026-05-01T10:00:00", "timeZone": ""}

        tz, source = _resolve_tz(start, svc)

        self.assertEqual(tz, "Europe/London")
        self.assertEqual(source, "mailbox")
        svc.get_mailbox_timezone.assert_called_once()

    def test_resolve_tz_final_fallback_when_mailbox_raises(self):
        """(c) timeZone absent AND get_mailbox_timezone raises → fallback, source='fallback'."""
        from calendars.outlook_pipelines.export import _TZ_FALLBACK, _resolve_tz

        svc = MagicMock()
        svc.get_mailbox_timezone.side_effect = RuntimeError("no mailbox")
        start = self._make_start_block(None)

        tz, source = _resolve_tz(start, svc)

        self.assertEqual(tz, _TZ_FALLBACK)
        self.assertEqual(source, "fallback")

    def test_resolve_tz_final_fallback_when_mailbox_returns_none(self):
        """(c-variant) timeZone absent AND get_mailbox_timezone returns None → fallback."""
        from calendars.outlook_pipelines.export import _TZ_FALLBACK, _resolve_tz

        svc = MagicMock()
        svc.get_mailbox_timezone.return_value = None
        start = self._make_start_block(None)

        tz, source = _resolve_tz(start, svc)

        self.assertEqual(tz, _TZ_FALLBACK)
        self.assertEqual(source, "fallback")

    def test_inferred_tz_is_recorded_per_event_not_once_per_process(self):
        """Every event with a guessed tz appears in result.tz_inferred.

        This is the point of the change: a warnings.warn fires once per process,
        so N guessed events left no per-event trace. The plan file must not carry
        the private marker, but the run report must name each affected event.
        """
        from calendars.outlook_pipelines.export import (
            OutlookExportProcessor,
            OutlookExportRequest,
        )

        # Two one-offs, neither carrying a timeZone; mailbox lookup also fails.
        def _no_tz(subject: str, day: str) -> dict[str, Any]:
            return {
                "type": "singleInstance",
                "subject": subject,
                "start": {"dateTime": f"{day}T09:00:00"},
                "end": {"dateTime": f"{day}T10:00:00"},
                "location": {},
            }

        svc = MagicMock()
        svc.list_events_in_range.return_value = [
            _no_tz("Alpha", "2026-04-01"),
            _no_tz("Beta", "2026-04-02"),
        ]
        svc.get_mailbox_timezone.return_value = None
        svc.get_event.side_effect = lambda _id: None

        request = OutlookExportRequest(
            service=svc,
            calendar=None,
            from_date="2026-04-01",
            to_date="2026-04-30",
            out_path=None,
            dry_run=False,
            verbose=False,
        )
        envelope = OutlookExportProcessor().process(request)
        self.assertTrue(envelope.ok())
        result = envelope.payload

        # Both events recorded, with subject and the guessed value.
        self.assertEqual(len(result.tz_inferred), 2)
        self.assertEqual(sorted(i["subject"] for i in result.tz_inferred), ["Alpha", "Beta"])
        self.assertTrue(all(i["source"] == "fallback" for i in result.tz_inferred))

        # The private provenance marker must never reach the plan.
        for ev in result.events:
            self.assertNotIn("_tz_source", ev)


if __name__ == "__main__":
    unittest.main()
