"""Tests for OutlookExportProcessor.

Unit tests for the Outlook export-plan pipeline (export.py)."""

from __future__ import annotations

import unittest
from typing import Any

from tests.calendars_tests.outlook_export_helpers import (
    DOCTOR_ONEOFF,
    HOLIDAY_ALLDAY,
    SWIM_OCCURRENCE,
    UNSUPPORTED_OCCURRENCE,
    _make_fake_service,
    _make_unsupported_master,
    _make_weekly_master,
)


class TestOutlookExportProcessor(unittest.TestCase):
    """Tests for OutlookExportProcessor."""

    def _make_request(self, svc, **kwargs):
        from calendars.outlook_pipelines.export import OutlookExportRequest

        return OutlookExportRequest(
            service=svc,
            calendar=None,
            from_date="2026-01-01",
            to_date="2026-06-30",
            out_path=None,
            dry_run=False,
            verbose=False,
            **kwargs,
        )

    def _run(self, events: list[dict[str, Any]], **kwargs):
        from calendars.outlook_pipelines.export import OutlookExportProcessor

        svc = _make_fake_service(events)
        request = self._make_request(svc, **kwargs)
        proc = OutlookExportProcessor()
        envelope = proc.process(request)
        self.assertTrue(envelope.ok(), msg=f"Processor failed: {envelope.diagnostics}")
        return envelope.payload

    def test_one_off_event(self):
        """One-off event is exported with correct field values; no recurrence keys."""
        result = self._run([DOCTOR_ONEOFF])
        self.assertEqual(result.event_count, 1)
        ev = result.events[0]

        # Required key-by-key assertions per spec
        self.assertEqual(ev["subject"], "Doctor")
        self.assertEqual(ev["start"], "2026-03-10T09:00:00")
        self.assertEqual(ev["end"], "2026-03-10T10:00:00")
        self.assertEqual(ev["tz"], "America/Toronto")

        # Absent keys must not be present
        self.assertNotIn("repeat", ev)
        self.assertNotIn("interval", ev)
        self.assertNotIn("byday", ev)
        self.assertNotIn("start_time", ev)
        self.assertNotIn("end_time", ev)
        self.assertNotIn("range", ev)

        # Exact key set
        expected_keys = {"subject", "start", "end", "tz"}
        self.assertEqual(set(ev.keys()), expected_keys)

    def test_weekly_recurring_series(self):
        """Weekly recurring series is reversed correctly from master payload."""
        result = self._run([SWIM_OCCURRENCE])
        self.assertEqual(result.event_count, 1)
        ev = result.events[0]

        # Key-by-key per spec
        self.assertEqual(ev["subject"], "Swim")
        self.assertEqual(ev["repeat"], "weekly")
        self.assertEqual(ev["byday"], ["MO", "WE"])
        self.assertEqual(ev["start_time"], "18:00")
        self.assertEqual(ev["end_time"], "19:00")
        self.assertEqual(ev["range"], {"start_date": "2026-01-06", "until": "2026-06-30"})
        self.assertEqual(ev["tz"], "America/Toronto")

        # interval==1 must be absent
        self.assertNotIn("interval", ev)

        # Absent one-off keys
        self.assertNotIn("start", ev)
        self.assertNotIn("end", ev)

        # Exact key set
        expected_keys = {"subject", "repeat", "byday", "start_time", "end_time", "range", "tz"}
        self.assertEqual(set(ev.keys()), expected_keys)

    def test_all_day_event(self):
        """All-day event uses date strings; no start_time, end_time, or tz."""
        result = self._run([HOLIDAY_ALLDAY])
        self.assertEqual(result.event_count, 1)
        ev = result.events[0]

        self.assertEqual(ev["subject"], "Holiday")
        self.assertEqual(ev["start"], "2026-05-18")
        self.assertEqual(ev["end"], "2026-05-18")

        # Absent keys per spec
        self.assertNotIn("start_time", ev)
        self.assertNotIn("end_time", ev)
        self.assertNotIn("tz", ev)
        self.assertNotIn("repeat", ev)
        self.assertNotIn("interval", ev)
        self.assertNotIn("byday", ev)
        self.assertNotIn("range", ev)

        # Exact key set
        expected_keys = {"subject", "start", "end"}
        self.assertEqual(set(ev.keys()), expected_keys)

    def test_unsupported_pattern_relative_monthly(self):
        """relativeMonthly pattern is skipped with reason='unsupported_pattern'."""
        result = self._run([UNSUPPORTED_OCCURRENCE])
        # Monthly standup skipped
        self.assertEqual(result.event_count, 0)
        self.assertEqual(len(result.skipped), 1)
        skip = result.skipped[0]
        self.assertEqual(skip["reason"], "unsupported_pattern")
        self.assertEqual(skip["pattern_type"], "relativeMonthly")

    def test_unsupported_pattern_yearly_variants(self):
        """absoluteYearly and relativeYearly patterns are each skipped with loud failure."""
        cases = [
            ("absoluteYearly", "Annual review", "master-yearly-1", "2026-01-01"),
            ("relativeYearly", "Yearly check", "master-ryearly-1", "2026-03-01"),
        ]
        for pattern_type, subject, master_id, date in cases:
            with self.subTest(pattern_type):
                occ = {
                    "type": "occurrence",
                    "subject": subject,
                    "seriesMasterId": master_id,
                    "start": {"dateTime": f"{date}T10:00:00", "timeZone": "America/Toronto"},
                    "end": {"dateTime": f"{date}T11:00:00", "timeZone": "America/Toronto"},
                    "location": {},
                }
                master = _make_unsupported_master(subject, pattern_type)
                svc = _make_fake_service([occ])
                svc.get_event.side_effect = lambda eid, master=master, master_id=master_id: (
                    master if eid == master_id else None
                )

                from calendars.outlook_pipelines.export import (
                    OutlookExportProcessor,
                    OutlookExportRequest,
                )

                request = OutlookExportRequest(
                    service=svc,
                    calendar=None,
                    from_date="2026-01-01",
                    to_date="2026-12-31",
                    out_path=None,
                )
                envelope = OutlookExportProcessor().process(request)
                result = envelope.payload
                self.assertEqual(result.event_count, 0)
                self.assertEqual(len(result.skipped), 1)
                self.assertEqual(result.skipped[0]["reason"], "unsupported_pattern")
                self.assertEqual(result.skipped[0]["pattern_type"], pattern_type)

    def test_full_fixture_round_trip(self):
        """Combined fixture: one-off + weekly + all-day + unsupported = 3 events, 1 skipped."""
        all_events = [DOCTOR_ONEOFF, SWIM_OCCURRENCE, HOLIDAY_ALLDAY, UNSUPPORTED_OCCURRENCE]
        result = self._run(all_events)

        self.assertEqual(result.event_count, 3)
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(result.skipped[0]["reason"], "unsupported_pattern")
        self.assertEqual(result.skipped[0]["pattern_type"], "relativeMonthly")

    def test_orphaned_master_skipped(self):
        """When get_event() returns None the occurrence is skipped as orphaned_master."""
        occ = {
            "type": "occurrence",
            "subject": "Ghost event",
            "seriesMasterId": "nonexistent-master",
            "start": {"dateTime": "2026-02-01T10:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-02-01T11:00:00", "timeZone": "America/Toronto"},
            "location": {},
        }
        svc = _make_fake_service([occ])
        svc.get_event.return_value = None

        from calendars.outlook_pipelines.export import OutlookExportProcessor, OutlookExportRequest

        request = OutlookExportRequest(
            service=svc, calendar=None, from_date="2026-01-01", to_date="2026-12-31", out_path=None
        )
        envelope = OutlookExportProcessor().process(request)
        result = envelope.payload
        self.assertEqual(result.event_count, 0)
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(result.skipped[0]["reason"], "orphaned_master")

    def test_interval_greater_than_one_emitted(self):
        """interval > 1 is emitted explicitly in the plan event."""
        master = _make_weekly_master(
            subject="Triweekly swim",
            days_of_week=["tuesday"],
            interval=3,
            start_date="2026-01-06",
            end_date="2026-06-30",
            tz="America/Toronto",
        )
        occ = {
            "type": "occurrence",
            "subject": "Triweekly swim",
            "seriesMasterId": "master-tri-1",
            "start": {"dateTime": "2026-01-06T18:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-06T19:00:00", "timeZone": "America/Toronto"},
            "location": {},
        }
        svc = _make_fake_service([occ])
        svc.get_event.side_effect = lambda eid: master if eid == "master-tri-1" else None

        from calendars.outlook_pipelines.export import OutlookExportProcessor, OutlookExportRequest

        request = OutlookExportRequest(
            service=svc, calendar=None, from_date="2026-01-01", to_date="2026-06-30", out_path=None
        )
        envelope = OutlookExportProcessor().process(request)
        result = envelope.payload
        self.assertEqual(result.event_count, 1)
        ev = result.events[0]
        self.assertEqual(ev["interval"], 3)

    def test_missing_interval_skipped(self):
        """Master with no interval key is skipped with reason='missing_interval'."""
        master = {
            "type": "seriesMaster",
            "subject": "Interval-less",
            "start": {"dateTime": "2026-01-06T10:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-06T11:00:00", "timeZone": "America/Toronto"},
            "location": {},
            "recurrence": {
                "pattern": {"type": "weekly", "daysOfWeek": ["monday"]},  # no interval key
                "range": {"type": "noEnd", "startDate": "2026-01-06"},
            },
        }
        occ = {
            "type": "occurrence",
            "subject": "Interval-less",
            "seriesMasterId": "master-nointerval",
            "start": {"dateTime": "2026-01-06T10:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-06T11:00:00", "timeZone": "America/Toronto"},
            "location": {},
        }
        svc = _make_fake_service([occ])
        svc.get_event.side_effect = lambda eid: master if eid == "master-nointerval" else None

        from calendars.outlook_pipelines.export import OutlookExportProcessor, OutlookExportRequest

        request = OutlookExportRequest(
            service=svc, calendar=None, from_date="2026-01-01", to_date="2026-06-30", out_path=None
        )
        envelope = OutlookExportProcessor().process(request)
        result = envelope.payload
        self.assertEqual(result.event_count, 0)
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(result.skipped[0]["reason"], "missing_interval")

    def test_numbered_range_emits_count(self):
        """range.type=='numbered' emits count and no until in range."""
        master = {
            "type": "seriesMaster",
            "subject": "Counted event",
            "start": {"dateTime": "2026-01-06T09:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-06T10:00:00", "timeZone": "America/Toronto"},
            "location": {},
            "recurrence": {
                "pattern": {"type": "daily", "interval": 1},
                "range": {"type": "numbered", "startDate": "2026-01-06", "numberOfOccurrences": 10},
            },
        }
        occ = {
            "type": "occurrence",
            "subject": "Counted event",
            "seriesMasterId": "master-counted",
            "start": {"dateTime": "2026-01-06T09:00:00", "timeZone": "America/Toronto"},
            "end": {"dateTime": "2026-01-06T10:00:00", "timeZone": "America/Toronto"},
            "location": {},
        }
        svc = _make_fake_service([occ])
        svc.get_event.side_effect = lambda eid: master if eid == "master-counted" else None

        from calendars.outlook_pipelines.export import OutlookExportProcessor, OutlookExportRequest

        request = OutlookExportRequest(
            service=svc, calendar=None, from_date="2026-01-01", to_date="2026-06-30", out_path=None
        )
        envelope = OutlookExportProcessor().process(request)
        result = envelope.payload
        self.assertEqual(result.event_count, 1)
        ev = result.events[0]
        self.assertEqual(ev["count"], 10)
        self.assertEqual(ev["range"], {"start_date": "2026-01-06"})
        self.assertNotIn("until", ev.get("range", {}))

    def test_no_service_returns_error(self):
        """Processor fails loudly when service is None."""
        from calendars.outlook_pipelines.export import OutlookExportProcessor, OutlookExportRequest

        request = OutlookExportRequest(
            service=None, calendar=None, from_date=None, to_date=None, out_path=None
        )
        envelope = OutlookExportProcessor().process(request)
        self.assertFalse(envelope.ok())


if __name__ == "__main__":
    unittest.main()
