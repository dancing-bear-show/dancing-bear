"""Additional tests for schedule/pipeline.py covering previously uncovered lines: event times, expansion window, weekly occurrences and Outlook service/event application."""

from __future__ import annotations

import datetime as dt
import unittest
from unittest.mock import MagicMock, patch

from core.auth import OutlookServiceConfig
from schedule.pipeline import (
    RecurrenceExpansionConfig,
    _apply_outlook_events,
    _build_outlook_service,
    _calculate_expansion_window,
    _expand_weekly_occurrences,
    _extract_event_times,
)


class TestExtractEventTimes(unittest.TestCase):
    def test_returns_times_for_valid_event(self):
        ev = {
            "start_time": "10:00",
            "end_time": "11:00",
            "range": {"start_date": "2025-01-01", "until": "2025-01-31"},
        }
        result = _extract_event_times(ev, "2025-01-01", "2025-01-31")
        self.assertIsNotNone(result)
        self.assertEqual(result[0], "10:00")
        self.assertEqual(result[1], "11:00")

    def test_returns_none_when_missing_start_time(self):
        ev = {"end_time": "11:00", "range": {"start_date": "2025-01-01"}}
        result = _extract_event_times(ev, "2025-01-01", "2025-01-31")
        self.assertIsNone(result)

    def test_uses_window_dates_when_no_range(self):
        ev = {"start_time": "10:00", "end_time": "11:00"}
        result = _extract_event_times(ev, "2025-01-15", "2025-01-17")
        self.assertIsNotNone(result)
        self.assertEqual(result[2], "2025-01-15")  # range_start from win_from

    def test_start_time_used_as_end_when_end_missing(self):
        ev = {
            "start_time": "10:00",
            "range": {"start_date": "2025-01-01", "until": "2025-01-31"},
        }
        result = _extract_event_times(ev, "2025-01-01", "2025-01-31")
        self.assertIsNotNone(result)
        self.assertEqual(result[1], "10:00")  # end_time == start_time fallback


class TestCalculateExpansionWindow(unittest.TestCase):
    def test_within_window(self):
        result = _calculate_expansion_window("2025-01-01", "2025-01-31", "2025-01-15", "2025-01-20")
        self.assertIsNotNone(result)
        cur, end = result
        self.assertEqual(cur, dt.date(2025, 1, 15))
        self.assertEqual(end, dt.date(2025, 1, 20))

    def test_range_contains_window(self):
        result = _calculate_expansion_window("2025-01-01", "2025-12-31", "2025-03-01", "2025-04-30")
        self.assertIsNotNone(result)

    def test_no_overlap_returns_none(self):
        result = _calculate_expansion_window("2025-01-01", "2025-01-10", "2025-02-01", "2025-02-28")
        self.assertIsNone(result)

    def test_exact_boundary(self):
        result = _calculate_expansion_window("2025-01-15", "2025-01-15", "2025-01-01", "2025-01-31")
        self.assertIsNotNone(result)


class TestExpandWeeklyOccurrences(unittest.TestCase):
    def test_expands_weekly(self):
        ev = {"byday": ["MO", "WE"]}
        start = dt.date(2025, 1, 13)  # Monday
        end = dt.date(2025, 1, 19)  # Sunday
        config = RecurrenceExpansionConfig(
            start_date=start,
            end_date=end,
            start_time="10:00",
            end_time="11:00",
            excluded_dates=set(),
        )
        result = _expand_weekly_occurrences(ev, config)
        self.assertEqual(len(result), 2)

    def test_returns_empty_when_no_byday(self):
        ev = {}
        config = RecurrenceExpansionConfig(
            start_date=dt.date(2025, 1, 13),
            end_date=dt.date(2025, 1, 19),
            start_time="10:00",
            end_time="11:00",
            excluded_dates=set(),
        )
        result = _expand_weekly_occurrences(ev, config)
        self.assertEqual(result, [])

    def test_returns_empty_when_invalid_byday(self):
        ev = {"byday": ["XX", "YY"]}
        config = RecurrenceExpansionConfig(
            start_date=dt.date(2025, 1, 13),
            end_date=dt.date(2025, 1, 19),
            start_time="10:00",
            end_time="11:00",
            excluded_dates=set(),
        )
        result = _expand_weekly_occurrences(ev, config)
        self.assertEqual(result, [])


class TestBuildOutlookService(unittest.TestCase):
    def test_returns_error_on_runtime_error(self):
        auth = OutlookServiceConfig()
        with patch(
            "schedule.pipeline_verify.build_outlook_service", side_effect=RuntimeError("no creds")
        ):
            svc, err = _build_outlook_service(auth)
            self.assertIsNone(svc)
            self.assertIn("no creds", err)

    def test_returns_error_on_import_or_value_error(self):
        # _build_outlook_service narrows to (ImportError, OSError, ValueError) for non-auth errors
        auth = OutlookServiceConfig()
        with patch(
            "schedule.pipeline_verify.build_outlook_service", side_effect=ValueError("unavailable")
        ):
            svc, err = _build_outlook_service(auth)
            self.assertIsNone(svc)
            self.assertIn("unavailable", err)


class TestApplyOutlookEvents(unittest.TestCase):
    def _make_svc(self):
        svc = MagicMock()
        svc.ensure_calendar.return_value = "cal-id"
        svc.get_calendar_id_by_name.return_value = "cal-id"
        svc.create_event.return_value = {"id": "event-id-1"}
        svc.create_recurring_event.return_value = {"id": "recurring-event-id"}
        return svc

    def test_creates_one_off_event(self):
        svc = self._make_svc()
        events = [{"subject": "Meeting", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        rc, logs = _apply_outlook_events(events, calendar_name="Work", service=svc)
        self.assertEqual(rc, 0)
        self.assertTrue(any("Meeting" in log for log in logs))

    def test_creates_recurring_event(self):
        svc = self._make_svc()
        events = [
            {
                "subject": "Daily Standup",
                "repeat": "daily",
                "start_time": "09:00",
                "end_time": "09:30",
                "range": {"start_date": "2025-01-15", "until": "2025-01-31"},
            }
        ]
        rc, _logs = _apply_outlook_events(events, calendar_name="Work", service=svc)
        self.assertEqual(rc, 0)

    def test_skips_event_without_subject(self):
        svc = self._make_svc()
        events = [{"start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        rc, logs = _apply_outlook_events(events, calendar_name=None, service=svc)
        self.assertEqual(rc, 0)
        self.assertTrue(any("Skipping" in log for log in logs))

    def test_skips_event_with_insufficient_fields(self):
        svc = self._make_svc()
        events = [{"subject": "Orphan"}]  # no start/end and no repeat
        rc, logs = _apply_outlook_events(events, calendar_name=None, service=svc)
        self.assertEqual(rc, 0)
        self.assertTrue(any("Skipping" in log for log in logs))

    def test_handles_create_failure(self):
        svc = self._make_svc()
        svc.create_event.side_effect = Exception("API error")
        events = [{"subject": "Fail Event", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        rc, _logs = _apply_outlook_events(events, calendar_name=None, service=svc)
        self.assertEqual(rc, 2)

    def test_ensure_calendar_failure_fallback(self):
        svc = self._make_svc()
        svc.ensure_calendar.side_effect = Exception("calendar not found")
        svc.get_calendar_id_by_name.return_value = "cal-id-from-name"
        svc.create_event.return_value = {"id": "eid"}
        events = [{"subject": "Test", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        rc, _logs = _apply_outlook_events(events, calendar_name="Work", service=svc)
        self.assertEqual(rc, 0)

    def test_no_calendar_name(self):
        svc = self._make_svc()
        events = [{"subject": "Test", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        rc, _logs = _apply_outlook_events(events, calendar_name=None, service=svc)
        self.assertEqual(rc, 0)

    def test_event_id_in_log_when_available(self):
        svc = self._make_svc()
        svc.create_event.return_value = {"id": "my-event-id"}
        events = [{"subject": "With ID", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        _rc, logs = _apply_outlook_events(events, calendar_name=None, service=svc)
        self.assertTrue(any("my-event-id" in log for log in logs))

    def test_event_without_id_in_response(self):
        svc = self._make_svc()
        svc.create_event.return_value = {}
        events = [{"subject": "No ID", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        rc, logs = _apply_outlook_events(events, calendar_name=None, service=svc)
        self.assertEqual(rc, 0)
        self.assertTrue(any("No ID" in log for log in logs))


if __name__ == "__main__":
    unittest.main()
