"""Unit tests for GoogleCalendarProvider.add_event.

Covers:
- add_event emits a correct RRULE for a recurring CalendarEvent
- building an RRULE refuses an unknown repeat value
"""

from __future__ import annotations

import unittest

from tests.calendars_tests.google_calendar_provider_helpers import _FakeSvc


class TestAddEvent(unittest.TestCase):
    """add_event translates CalendarEvent to calendar/v3 body and returns persisted event."""

    def _provider(self):
        from calendars.importer.google_provider import GoogleCalendarProvider

        svc = _FakeSvc()
        return GoogleCalendarProvider(svc=svc, calendar_id="primary"), svc

    def test_add_single_timed_event(self) -> None:
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider()
        event = CalendarEvent(
            id="",
            subject="Team Lunch",
            start="2026-09-10T12:00:00",
            end="2026-09-10T13:00:00",
            calendar="primary",
            tz="America/Toronto",
            location="Cafe",
        )
        result = provider.add_event(event)

        self.assertEqual(len(svc.inserted), 1)
        _cal_id, body = svc.inserted[0]
        self.assertEqual(_cal_id, "primary")
        self.assertEqual(body["summary"], "Team Lunch")
        self.assertEqual(body["location"], "Cafe")
        self.assertEqual(body["start"]["dateTime"], "2026-09-10T12:00:00")
        self.assertNotIn("recurrence", body)
        self.assertEqual(result.id, "new_ev_1")
        # A non-recurring event must come back non-recurring — the recurrence
        # carry-forward must not invent a repeat that was never submitted.
        self.assertEqual(result.subject, "Team Lunch")
        self.assertIsNone(result.repeat)
        self.assertEqual(result.byday, [])
        self.assertEqual(result.location, "Cafe")

    def test_add_recurring_weekly_emits_rrule(self) -> None:
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider()
        event = CalendarEvent(
            id="",
            subject="Yoga",
            start="2026-10-05T07:00:00",
            end="2026-10-05T08:00:00",
            calendar="primary",
            tz="America/Toronto",
            repeat="weekly",
            byday=["MO", "WE", "FR"],
            # interval omitted: CalendarEvent's documented semantics are that
            # 1 is represented as absent/None, so passing interval=1 here would
            # contradict the shared model and could mask a normalization bug.
            range={"start_date": "2026-10-05", "until": "2026-12-31"},
        )
        result = provider.add_event(event)

        # The persisted event must come back with its recurrence intact — a
        # caller reads the return value, not the request it just sent.
        self.assertEqual(result.subject, "Yoga")
        self.assertEqual(result.repeat, "weekly")
        self.assertEqual(result.byday, ["MO", "WE", "FR"])

        self.assertEqual(len(svc.inserted), 1)
        _cal_id, body = svc.inserted[0]
        recurrence = body.get("recurrence", [])
        self.assertTrue(
            any("RRULE:" in r for r in recurrence), "RRULE must be present in recurrence"
        )
        rrule_line = next(r for r in recurrence if "RRULE:" in r)
        self.assertIn("FREQ=WEEKLY", rrule_line)
        self.assertIn("BYDAY=MO,WE,FR", rrule_line)
        # interval=1 -> omitted from RRULE
        self.assertNotIn("INTERVAL", rrule_line)
        self.assertIn("UNTIL=20261231", rrule_line)

    def test_add_recurring_daily_with_count(self) -> None:
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider()
        event = CalendarEvent(
            id="",
            subject="Sprint Daily",
            start="2026-11-01T09:00:00",
            end="2026-11-01T09:15:00",
            calendar="primary",
            repeat="daily",
            count=10,
        )
        provider.add_event(event)

        _cal_id, body = svc.inserted[0]
        rrule_line = next(r for r in body["recurrence"] if "RRULE:" in r)
        self.assertIn("FREQ=DAILY", rrule_line)
        self.assertIn("COUNT=10", rrule_line)
        self.assertNotIn("UNTIL", rrule_line)

    def test_add_event_with_interval_gt_1(self) -> None:
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider()
        event = CalendarEvent(
            id="",
            subject="Bi-weekly",
            start="2026-10-01T10:00:00",
            end="2026-10-01T11:00:00",
            calendar="primary",
            repeat="weekly",
            byday=["TH"],
            interval=2,
        )
        provider.add_event(event)

        _cal_id, body = svc.inserted[0]
        rrule_line = next(r for r in body["recurrence"] if "RRULE:" in r)
        self.assertIn("INTERVAL=2", rrule_line)


class TestBuildRruleRefusesUnknownRepeat(unittest.TestCase):
    """An unrecognised repeat must raise, not silently become WEEKLY.

    Defaulting to WEEKLY persists a recurrence the caller never asked for —
    writing a wrong rule into a real calendar, which is worse than the
    read-side degradation this provider already refuses.
    """

    def test_unknown_repeat_raises(self) -> None:
        from calendars.gmail_types import CalendarEvent
        from calendars.importer.google_provider import _build_rrule

        event = CalendarEvent(
            id="",
            subject="Anniversary",
            start="2026-06-15T12:00:00",
            end="2026-06-15T13:00:00",
            calendar="primary",
            repeat="yearly",
        )
        with self.assertRaises(ValueError) as ctx:
            _build_rrule(event)
        self.assertIn("yearly", str(ctx.exception))

    def test_known_repeats_still_build(self) -> None:
        from calendars.gmail_types import CalendarEvent
        from calendars.importer.google_provider import _build_rrule

        for repeat, freq in (("daily", "DAILY"), ("weekly", "WEEKLY"), ("monthly", "MONTHLY")):
            with self.subTest(repeat=repeat):
                event = CalendarEvent(
                    id="",
                    subject="X",
                    start="2026-06-15T12:00:00",
                    end="2026-06-15T13:00:00",
                    calendar="primary",
                    repeat=repeat,
                )
                self.assertIn(f"FREQ={freq}", _build_rrule(event))


if __name__ == "__main__":
    unittest.main()
