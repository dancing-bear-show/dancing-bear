"""Unit tests for GoogleCalendarProvider: listing events and recurrence parsing.

Covers:
- isinstance(provider, CalendarProvider) conformance
- RRULE parsing: weekly with BYDAY+INTERVAL, daily, monthly, UNTIL vs COUNT
- Unrepresentable forms (FREQ=YEARLY, BYSETPOS, BYMONTHDAY, multiple RRULEs, RDATE) skipped
- EXDATE -> exdates
- All-day event
"""

from __future__ import annotations

import unittest
from typing import Any

from tests.calendars_tests.google_calendar_provider_helpers import _FakeSvc

# ---------------------------------------------------------------------------
# Helpers to build Google Calendar API event dicts
# ---------------------------------------------------------------------------


def _timed_event(
    ev_id: str,
    summary: str,
    start_dt: str,
    end_dt: str,
    tz: str = "America/Toronto",
    location: str | None = None,
    recurrence: list[str] | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "id": ev_id,
        "summary": summary,
        "start": {"dateTime": start_dt, "timeZone": tz},
        "end": {"dateTime": end_dt, "timeZone": tz},
    }
    if location:
        ev["location"] = location
    if recurrence:
        ev["recurrence"] = recurrence
    return ev


def _allday_event(ev_id: str, summary: str, date: str, days: int = 1) -> dict[str, Any]:
    """Build an all-day event the way calendar/v3 really returns one.

    Google's end.date is EXCLUSIVE — the day AFTER the last covered day — so a
    single-day event on 2026-07-01 comes back as end.date 2026-07-02. The
    earlier fixture set end == start, which no real response does, and so could
    not catch an off-by-one in the exclusive->inclusive conversion.
    """
    import datetime as _d

    start = _d.date.fromisoformat(date)
    return {
        "id": ev_id,
        "summary": summary,
        "start": {"date": date},
        "end": {"date": (start + _d.timedelta(days=days)).isoformat()},
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGoogleCalendarProviderConformance(unittest.TestCase):
    """Verify CalendarProvider protocol conformance."""

    def test_isinstance_calendar_provider(self) -> None:
        from calendars.importer.base import CalendarProvider
        from calendars.importer.google_provider import GoogleCalendarProvider

        svc = _FakeSvc()
        provider = GoogleCalendarProvider(svc=svc)
        self.assertIsInstance(provider, CalendarProvider)


class TestListEventsNonRecurring(unittest.TestCase):
    def _make_provider(self, events: list[dict[str, Any]]):
        from calendars.importer.google_provider import GoogleCalendarProvider

        svc = _FakeSvc(events=events)
        return GoogleCalendarProvider(svc=svc, calendar_id="primary")

    def test_single_timed_event(self) -> None:
        ev = _timed_event("e1", "Meeting", "2026-03-01T10:00:00", "2026-03-01T11:00:00")
        provider = self._make_provider([ev])
        results = provider.list_events(("2026-03-01", "2026-04-01"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertEqual(ce.id, "e1")
        self.assertEqual(ce.subject, "Meeting")
        self.assertEqual(ce.start, "2026-03-01T10:00:00")
        self.assertEqual(ce.end, "2026-03-01T11:00:00")
        self.assertEqual(ce.tz, "America/Toronto")
        self.assertIsNone(ce.repeat)
        self.assertEqual(ce.byday, [])

    def test_all_day_event(self) -> None:
        ev = _allday_event("e2", "Holiday", "2026-07-01")
        provider = self._make_provider([ev])
        results = provider.list_events(("2026-07-01", "2026-08-01"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertEqual(ce.id, "e2")
        self.assertEqual(ce.subject, "Holiday")
        self.assertEqual(ce.start, "2026-07-01")
        self.assertEqual(ce.end, "2026-07-01")
        self.assertIsNone(ce.tz)
        self.assertIsNone(ce.repeat)

    def test_event_with_location(self) -> None:
        ev = _timed_event(
            "e3", "Gym", "2026-03-01T09:00:00", "2026-03-01T10:00:00", location="The Gym"
        )
        provider = self._make_provider([ev])
        results = provider.list_events(("2026-03-01", "2026-04-01"))
        self.assertEqual(results[0].location, "The Gym")


class TestRRULEParsing(unittest.TestCase):
    """RRULE parsing: assert CalendarEvent fields key-by-key."""

    def _provider_with(self, ev: dict[str, Any]):
        from calendars.importer.google_provider import GoogleCalendarProvider

        svc = _FakeSvc(events=[ev])
        return GoogleCalendarProvider(svc=svc, calendar_id="primary")

    def test_weekly_byday_interval_until(self) -> None:
        ev = _timed_event(
            "r1",
            "Class",
            "2026-01-05T09:00:00",
            "2026-01-05T10:00:00",
            recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO,WE;INTERVAL=2;UNTIL=20260630T235959Z"],
        )
        provider = self._provider_with(ev)
        results = provider.list_events(("2026-01-01", "2026-07-01"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertEqual(ce.repeat, "weekly")
        self.assertEqual(ce.byday, ["MO", "WE"])  # uppercase 2-char
        self.assertEqual(ce.interval, 2)  # > 1, so set
        self.assertIsNotNone(ce.range)
        self.assertEqual(ce.range["until"], "2026-06-30")
        self.assertIsNone(ce.count)
        self.assertEqual(ce.start_time, "09:00")
        self.assertEqual(ce.end_time, "10:00")

    def test_weekly_no_interval_uses_none(self) -> None:
        """interval=1 must produce None, not 1."""
        ev = _timed_event(
            "r2",
            "Standup",
            "2026-02-02T14:00:00",
            "2026-02-02T14:30:00",
            recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO;INTERVAL=1"],
        )
        provider = self._provider_with(ev)
        results = provider.list_events(("2026-02-01", "2026-03-01"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertEqual(ce.repeat, "weekly")
        self.assertEqual(ce.byday, ["MO"])
        self.assertIsNone(ce.interval)  # interval=1 -> None

    def test_daily_no_byday(self) -> None:
        ev = _timed_event(
            "r3",
            "Morning Run",
            "2026-04-01T07:00:00",
            "2026-04-01T07:30:00",
            recurrence=["RRULE:FREQ=DAILY;COUNT=10"],
        )
        provider = self._provider_with(ev)
        results = provider.list_events(("2026-04-01", "2026-04-30"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertEqual(ce.repeat, "daily")
        self.assertEqual(ce.byday, [])
        self.assertIsNone(ce.interval)
        self.assertEqual(ce.count, 10)
        self.assertIsNone(ce.range)

    def test_monthly_with_until(self) -> None:
        ev = _timed_event(
            "r4",
            "Monthly Review",
            "2026-01-15T13:00:00",
            "2026-01-15T14:00:00",
            recurrence=["RRULE:FREQ=MONTHLY;UNTIL=20261215T235959Z"],
        )
        provider = self._provider_with(ev)
        results = provider.list_events(("2026-01-01", "2026-12-31"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertEqual(ce.repeat, "monthly")
        self.assertIsNone(ce.interval)
        self.assertIsNone(ce.count)
        self.assertIsNotNone(ce.range)
        self.assertEqual(ce.range["until"], "2026-12-15")

    def test_byday_values_are_uppercase(self) -> None:
        """RRULE already uses uppercase; verify we don't accidentally lowercase them."""
        ev = _timed_event(
            "r5",
            "Triathlon Prep",
            "2026-05-01T06:00:00",
            "2026-05-01T07:00:00",
            recurrence=["RRULE:FREQ=WEEKLY;BYDAY=TU,TH,SA"],
        )
        provider = self._provider_with(ev)
        results = provider.list_events(("2026-05-01", "2026-06-01"))
        ce = results[0]
        for day in ce.byday:
            self.assertEqual(day, day.upper(), f"byday value {day!r} should be uppercase")


class TestUnrepresentableRRULEsSkipped(unittest.TestCase):
    """Unrepresentable recurrence forms must be skipped and recorded — never returned degraded."""

    def _provider_with(self, ev: dict[str, Any]):
        from calendars.importer.google_provider import GoogleCalendarProvider

        svc = _FakeSvc(events=[ev])
        return GoogleCalendarProvider(svc=svc, calendar_id="primary")

    def _assert_skipped_not_returned(self, ev: dict[str, Any], reason_fragment: str) -> None:
        provider = self._provider_with(ev)
        results = provider.list_events(("2026-01-01", "2026-12-31"))
        self.assertEqual(results, [], "Unrepresentable event must not be returned")
        self.assertEqual(
            len(provider.skipped), 1, "Unrepresentable event must be recorded in skipped"
        )
        skip = provider.skipped[0]
        self.assertIn("reason", skip, "skipped entry must have a 'reason' key")
        self.assertIn(
            reason_fragment.lower(),
            skip["reason"].lower(),
            f"Expected {reason_fragment!r} in reason {skip['reason']!r}",
        )

    def test_malformed_interval_skipped_not_silently_dropped(self) -> None:
        """A non-integer INTERVAL must skip, not degrade to plain weekly.

        Swallowing the ValueError left interval=None, so a series declaring
        INTERVAL=abc exported as an ordinary weekly event — a wrong plan that
        still passes every count-based check.
        """
        ev = _timed_event(
            "s10",
            "Class",
            "2026-01-05T09:00:00",
            "2026-01-05T10:00:00",
            recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO;INTERVAL=abc"],
        )
        self._assert_skipped_not_returned(ev, "malformed_interval")

    def test_malformed_count_skipped_not_silently_dropped(self) -> None:
        """A non-integer COUNT must skip, not turn a bounded series unbounded."""
        ev = _timed_event(
            "s11",
            "Standup",
            "2026-02-02T14:00:00",
            "2026-02-02T14:30:00",
            recurrence=["RRULE:FREQ=DAILY;COUNT=xyz"],
        )
        self._assert_skipped_not_returned(ev, "malformed_count")

    def test_valid_interval_and_count_still_parse(self) -> None:
        """The skip must not fire on well-formed values — no regression."""
        provider = self._provider_with(
            _timed_event(
                "ok1",
                "Class",
                "2026-01-05T09:00:00",
                "2026-01-05T10:00:00",
                recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO;INTERVAL=3"],
            )
        )
        results = provider.list_events(("2026-01-01", "2026-12-31"))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].interval, 3)
        self.assertEqual(provider.skipped, [])

    def test_freq_yearly_skipped(self) -> None:
        ev = _timed_event(
            "s1",
            "Anniversary",
            "2026-06-15T12:00:00",
            "2026-06-15T13:00:00",
            recurrence=["RRULE:FREQ=YEARLY"],
        )
        self._assert_skipped_not_returned(ev, "yearly")

    def test_bysetpos_skipped(self) -> None:
        ev = _timed_event(
            "s2",
            "Third Monday",
            "2026-03-16T09:00:00",
            "2026-03-16T10:00:00",
            recurrence=["RRULE:FREQ=MONTHLY;BYDAY=MO;BYSETPOS=3"],
        )
        self._assert_skipped_not_returned(ev, "bysetpos")

    def test_bymonthday_skipped(self) -> None:
        ev = _timed_event(
            "s3",
            "15th of Month",
            "2026-01-15T10:00:00",
            "2026-01-15T11:00:00",
            recurrence=["RRULE:FREQ=MONTHLY;BYMONTHDAY=15"],
        )
        self._assert_skipped_not_returned(ev, "bymonthday")

    def test_multiple_rrules_skipped(self) -> None:
        ev = _timed_event(
            "s4",
            "Complex Recur",
            "2026-02-02T08:00:00",
            "2026-02-02T09:00:00",
            recurrence=[
                "RRULE:FREQ=WEEKLY;BYDAY=MO",
                "RRULE:FREQ=MONTHLY;BYMONTHDAY=1",
            ],
        )
        self._assert_skipped_not_returned(ev, "multiple_rrules")

    def test_rdate_skipped(self) -> None:
        ev = _timed_event(
            "s5",
            "One-off Extra",
            "2026-03-01T10:00:00",
            "2026-03-01T11:00:00",
            recurrence=["RDATE;TZID=America/Toronto:20260301T100000"],
        )
        self._assert_skipped_not_returned(ev, "rdate")

    def test_skipped_is_reset_on_each_list_events_call(self) -> None:
        """provider.skipped resets each call — stale skip data must not accumulate."""
        from calendars.importer.google_provider import GoogleCalendarProvider

        ev_bad = _timed_event(
            "s6",
            "Yearly",
            "2026-01-01T00:00:00",
            "2026-01-01T01:00:00",
            recurrence=["RRULE:FREQ=YEARLY"],
        )
        ev_ok = _timed_event("s7", "Good", "2026-01-01T00:00:00", "2026-01-01T01:00:00")
        svc = _FakeSvc(events=[ev_bad])
        provider = GoogleCalendarProvider(svc=svc)
        provider.list_events(("2026-01-01", "2026-12-31"))
        self.assertEqual(len(provider.skipped), 1)

        svc.events = [ev_ok]
        results = provider.list_events(("2026-01-01", "2026-12-31"))
        self.assertEqual(provider.skipped, [], "skipped must reset on each call")
        self.assertEqual(len(results), 1)


class TestEXDATEParsing(unittest.TestCase):
    """EXDATE lines in the recurrence list must become exdates on CalendarEvent."""

    def test_exdate_single(self) -> None:
        from calendars.importer.google_provider import GoogleCalendarProvider

        ev = _timed_event(
            "ex1",
            "Weekly",
            "2026-05-04T09:00:00",
            "2026-05-04T10:00:00",
            recurrence=[
                "RRULE:FREQ=WEEKLY;BYDAY=MO",
                "EXDATE;TZID=America/Toronto:20260511T090000",
            ],
        )
        svc = _FakeSvc(events=[ev])
        provider = GoogleCalendarProvider(svc=svc)
        results = provider.list_events(("2026-05-01", "2026-06-01"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertIn("2026-05-11", ce.exdates)

    def test_exdate_multiple(self) -> None:
        from calendars.importer.google_provider import GoogleCalendarProvider

        ev = _timed_event(
            "ex2",
            "Daily",
            "2026-06-01T08:00:00",
            "2026-06-01T09:00:00",
            recurrence=[
                "RRULE:FREQ=DAILY",
                "EXDATE:20260603,20260610",
            ],
        )
        svc = _FakeSvc(events=[ev])
        provider = GoogleCalendarProvider(svc=svc)
        results = provider.list_events(("2026-06-01", "2026-06-30"))

        self.assertEqual(len(results), 1)
        ce = results[0]
        self.assertIn("2026-06-03", ce.exdates)
        self.assertIn("2026-06-10", ce.exdates)


if __name__ == "__main__":
    unittest.main()
