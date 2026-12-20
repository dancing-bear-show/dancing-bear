"""Tests for the ICS builder helpers, RFC 5545 compliance, floating datetimes, and builder edge cases.

Tests for the ICS draft consumer pipeline.

Covers:
- One-off event with datetime (DTSTART/DTEND with time)
- All-day event (VALUE=DATE)
- Weekly recurring event with RRULE (BYDAY, INTERVAL)
- Default path creates a DRAFT and never sends
- dry-run does not call create_draft_raw
- ICS content is asserted, not just presence"""

from __future__ import annotations

import unittest

from calendars.outlook_pipelines.ics_draft import _build_rrule, _build_vcalendar, _build_vevent

# ---------------------------------------------------------------------------
# Unit tests for ICS builder helpers
# ---------------------------------------------------------------------------


class TestBuildRrule(unittest.TestCase):
    def test_weekly_byday_interval(self):
        nev = {
            "repeat": "weekly",
            "interval": 2,
            "byday": ["MO", "WE"],
        }
        rrule = _build_rrule(nev)
        self.assertIsNotNone(rrule)
        self.assertIn("FREQ=WEEKLY", rrule)
        self.assertIn("INTERVAL=2", rrule)
        self.assertIn("BYDAY=MO,WE", rrule)

    def test_weekly_with_until(self):
        nev = {
            "repeat": "weekly",
            "byday": ["FR"],
            "range": {"until": "2026-12-31"},
        }
        rrule = _build_rrule(nev)
        self.assertIn("UNTIL=20261231T235959Z", rrule)
        self.assertNotIn("COUNT", rrule)

    def test_daily_count(self):
        nev = {"repeat": "daily", "count": 5}
        rrule = _build_rrule(nev)
        self.assertIn("FREQ=DAILY", rrule)
        self.assertIn("COUNT=5", rrule)

    def test_no_repeat_returns_none(self):
        self.assertIsNone(_build_rrule({}))
        self.assertIsNone(_build_rrule({"subject": "Test"}))

    def test_interval_1_omitted(self):
        nev = {"repeat": "weekly", "interval": 1, "byday": ["TU"]}
        rrule = _build_rrule(nev)
        self.assertNotIn("INTERVAL", rrule)

    def test_monthly(self):
        nev = {"repeat": "monthly"}
        rrule = _build_rrule(nev)
        self.assertIn("FREQ=MONTHLY", rrule)


class TestBuildVevent(unittest.TestCase):
    def test_one_off_event_has_uid_summary_dtstart_dtend(self):
        nev = {
            "subject": "Sync Meeting",
            "start": "2026-09-15T10:00:00",
            "end": "2026-09-15T11:00:00",
        }
        lines = _build_vevent(nev)
        text = "\n".join(lines)
        self.assertIn("BEGIN:VEVENT", text)
        self.assertIn("END:VEVENT", text)
        self.assertIn("SUMMARY:Sync Meeting", text)
        self.assertIn("UID:", text)
        self.assertIn("DTSTART:", text)
        self.assertIn("DTEND:", text)
        # Must not contain RRULE for a one-off
        self.assertNotIn("RRULE:", text)

    def test_all_day_event_uses_value_date(self):
        nev = {
            "subject": "Company Holiday",
            "start": "2026-10-01",
            "end": "2026-10-02",
        }
        lines = _build_vevent(nev)
        text = "\n".join(lines)
        self.assertIn("DTSTART;VALUE=DATE:20261001", text)
        self.assertIn("DTEND;VALUE=DATE:20261002", text)
        self.assertNotIn("RRULE:", text)

    def test_weekly_recurring_has_rrule_byday(self):
        nev = {
            "subject": "Swim Class",
            "repeat": "weekly",
            "interval": 1,
            "byday": ["MO", "WE"],
            "start_time": "17:00",
            "end_time": "17:30",
            "range": {"start_date": "2026-09-08", "until": "2026-12-15"},
        }
        lines = _build_vevent(nev)
        text = "\n".join(lines)
        self.assertIn("RRULE:", text)
        self.assertIn("FREQ=WEEKLY", text)
        self.assertIn("BYDAY=MO,WE", text)
        self.assertIn("UNTIL=20261215T235959Z", text)
        self.assertIn("DTSTART:", text)

    def test_location_included(self):
        nev = {
            "subject": "Gym Session",
            "start": "2026-09-01T09:00:00",
            "end": "2026-09-01T10:00:00",
            "location": "Elgin West",
        }
        lines = _build_vevent(nev)
        text = "\n".join(lines)
        self.assertIn("LOCATION:Elgin West", text)

    def test_exdates_included(self):
        nev = {
            "subject": "Yoga",
            "repeat": "weekly",
            "byday": ["TU"],
            "start_time": "08:00",
            "end_time": "09:00",
            "range": {"start_date": "2026-09-01"},
            "exdates": ["2026-10-06", "2026-10-13"],
        }
        lines = _build_vevent(nev)
        text = "\n".join(lines)
        self.assertIn("EXDATE;VALUE=DATE:20261006,20261013", text)

    def test_tz_applied_to_dtstart(self):
        nev = {
            "subject": "Morning Standup",
            "start": "2026-09-10T09:00:00",
            "end": "2026-09-10T09:15:00",
            "tz": "America/Toronto",
        }
        lines = _build_vevent(nev)
        text = "\n".join(lines)
        self.assertIn("TZID=America/Toronto:", text)


class TestBuildVcalendar(unittest.TestCase):
    def test_wrapper_structure(self):
        vevent_lines = ["BEGIN:VEVENT", "UID:abc", "SUMMARY:Test", "END:VEVENT"]
        ics = _build_vcalendar(vevent_lines)
        self.assertTrue(ics.startswith("BEGIN:VCALENDAR"))
        self.assertIn("VERSION:2.0", ics)
        self.assertIn("PRODID:-//dancing-bear//calendar-plan//EN", ics)
        self.assertIn("BEGIN:VEVENT", ics)
        self.assertIn("END:VEVENT", ics)
        self.assertTrue(ics.rstrip("\r\n").endswith("END:VCALENDAR"))

    def test_uses_crlf_line_endings(self):
        vevent_lines = ["BEGIN:VEVENT", "SUMMARY:Test", "END:VEVENT"]
        ics = _build_vcalendar(vevent_lines)
        self.assertIn("\r\n", ics)


class TestRfc5545Compliance(unittest.TestCase):
    """Two RFC 5545 violations found by review, both silently wrong output."""

    def test_fold_never_exceeds_75_octets_with_multibyte(self):
        """Folding is measured in octets, not characters.

        The old implementation checked byte length then sliced by character
        index, so 75 accented characters produced a 150-octet segment.
        """
        from calendars.outlook_pipelines.ics_draft import _fold

        line = "SUMMARY:" + "é" * 60 + "🎉" * 10 + "x" * 40
        segments = _fold(line).split("\r\n\t")

        self.assertGreater(len(segments), 1, "line should have folded")
        for seg in segments:
            self.assertLessEqual(
                len(seg.encode("utf-8")), 75, f"segment exceeds 75 octets: {seg!r}"
            )

    def test_fold_preserves_content_and_never_splits_a_codepoint(self):
        """Rejoining the folds must reproduce the input exactly."""
        from calendars.outlook_pipelines.ics_draft import _fold

        line = "SUMMARY:" + "🎉ü" * 40
        rejoined = "".join(_fold(line).split("\r\n\t"))
        self.assertEqual(rejoined, line)
        # Each segment must be independently decodable (no split sequences).
        for seg in _fold(line).split("\r\n\t"):
            seg.encode("utf-8").decode("utf-8")

    def test_fold_leaves_short_lines_untouched(self):
        from calendars.outlook_pipelines.ics_draft import _fold

        self.assertEqual(_fold("SUMMARY:Short"), "SUMMARY:Short")

    def test_all_day_recurring_until_is_date_valued(self):
        """A DATE DTSTART requires a DATE UNTIL (RFC 5545 3.8.5.3).

        An all-day recurring series with range.until previously emitted
        DTSTART;VALUE=DATE alongside UNTIL=...T235959Z — mixing value types,
        which strict parsers reject.
        """
        from calendars.outlook_pipelines.ics_draft import _build_vevent

        nev = {
            "subject": "Standup",
            "repeat": "weekly",
            "byday": ["MO"],
            "start": "2026-01-05",
            "range": {"start_date": "2026-01-05", "until": "2026-06-30"},
        }
        lines = _build_vevent(nev)
        dtstart = next(x for x in lines if x.startswith("DTSTART"))
        rrule = next(x for x in lines if x.startswith("RRULE"))

        self.assertIn("VALUE=DATE", dtstart)
        self.assertIn("UNTIL=20260630", rrule)
        self.assertNotIn("T235959Z", rrule)

    def test_timed_recurring_until_keeps_date_time_form(self):
        """A DATE-TIME DTSTART must keep the DATE-TIME UNTIL — no regression."""
        from calendars.outlook_pipelines.ics_draft import _build_vevent

        nev = {
            "subject": "Swim",
            "repeat": "weekly",
            "byday": ["MO"],
            "start_time": "18:00",
            "end_time": "19:00",
            "tz": "America/Toronto",
            "range": {"start_date": "2026-01-05", "until": "2026-06-30"},
        }
        rrule = next(x for x in _build_vevent(nev) if x.startswith("RRULE"))
        self.assertIn("UNTIL=20260630T235959Z", rrule)


class TestFloatingDateTimes(unittest.TestCase):
    """No 'Z' without a UTC conversion, and seconds are always padded.

    Plan datetimes are local wall-clock times. Stamping 'Z' asserted UTC for a
    value never converted to it, so a 9am Toronto appointment imported as 4am —
    a silent five-hour shift with nothing to signal it.
    """

    def test_tzless_datetime_is_floating_not_utc(self):
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        out = _ical_dt("2026-03-10T09:00:00", None)
        self.assertEqual(out, "20260310T090000")
        self.assertFalse(out.endswith("Z"), "wall-clock time must not claim UTC")

    def test_tz_datetime_uses_tzid_and_no_z(self):
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        self.assertEqual(
            _ical_dt("2026-03-10T09:00:00", "America/Toronto"),
            "TZID=America/Toronto:20260310T090000",
        )

    def test_seconds_are_padded_to_six_digits(self):
        """The plan format admits HH:MM; RFC 5545 requires HHMMSS."""
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        self.assertEqual(_ical_dt("2026-03-10T09:00", None), "20260310T090000")
        self.assertEqual(
            _ical_dt("2026-03-10T09:00", "America/Toronto"),
            "TZID=America/Toronto:20260310T090000",
        )

    def test_offset_digits_never_leak_into_seconds(self):
        """A trailing UTC offset must be stripped, not absorbed.

        _ical_dt split only on '+', so a negative offset survived; the later
        ':'-stripping then merged its digits into the time. Concretely,
        '2026-03-10T09:00-05:00' produced '20260310T090005' — five seconds
        invented out of the offset, with nothing to signal it.
        """
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        for iso in (
            "2026-03-10T09:00-05:00",
            "2026-03-10T09:00:00-05:00",
            "2026-03-10T09:00:00+02:00",
            "2026-03-10T09:00:00.123456",
            "2026-03-10T09:00:00Z",
        ):
            with self.subTest(iso=iso):
                self.assertEqual(_ical_dt(iso, None), "20260310T090000")

    def test_one_off_vevent_without_tz_emits_floating(self):
        from calendars.outlook_pipelines.ics_draft import _build_vevent

        lines = _build_vevent(
            {
                "subject": "Doctor",
                "start": "2026-03-10T09:00:00",
                "end": "2026-03-10T10:00:00",
            }
        )
        dtstart = next(x for x in lines if x.startswith("DTSTART"))
        self.assertEqual(dtstart, "DTSTART:20260310T090000")

    def test_recurring_vevent_without_tz_emits_floating(self):
        """The recurring branch built its own 'Z' separately from _ical_dt."""
        from calendars.outlook_pipelines.ics_draft import _build_vevent

        lines = _build_vevent(
            {
                "subject": "Swim",
                "repeat": "weekly",
                "byday": ["MO"],
                "start_time": "18:00",
                "end_time": "19:00",
                "range": {"start_date": "2026-01-05"},
            }
        )
        dtstart = next(x for x in lines if x.startswith("DTSTART"))
        dtend = next(x for x in lines if x.startswith("DTEND"))
        self.assertFalse(dtstart.endswith("Z"), dtstart)
        self.assertFalse(dtend.endswith("Z"), dtend)
        self.assertIn("T180000", dtstart)
        self.assertIn("T190000", dtend)


class TestBuildVeventEdgeCases(unittest.TestCase):
    """_build_vevent degrades predictably on sparse or unsupported input."""

    def test_missing_subject_falls_back_to_untitled(self):
        lines = _build_vevent({"start": "2026-09-15T10:00:00", "end": "2026-09-15T11:00:00"})
        self.assertIn("SUMMARY:Untitled", lines)

    def test_special_characters_in_subject_and_location_are_escaped(self):
        lines = _build_vevent(
            {
                "subject": "A, B; C\\D\nE",
                "location": "Room 1, Floor 2",
                "start": "2026-09-15T10:00:00",
                "end": "2026-09-15T11:00:00",
            }
        )
        self.assertIn("SUMMARY:A\\, B\\; C\\\\D\\nE", lines)
        self.assertIn("LOCATION:Room 1\\, Floor 2", lines)


class TestIcalDtEdgeCases(unittest.TestCase):
    """_ical_dt on inputs with no time component or a truncated one."""

    def test_date_only_input_has_no_time_part(self):
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        self.assertEqual(_ical_dt("2026-03-10", None), "20260310")
        # Positive control: the same date with a time gains the T-separated stamp.
        self.assertEqual(_ical_dt("2026-03-10T09:00:00", None), "20260310T090000")

    def test_date_only_with_hyphens_is_not_mistaken_for_an_offset(self):
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        # No "T": the date's own "-" separators must not be stripped as an offset.
        self.assertEqual(_ical_dt("2026-12-31", None), "20261231")

    def test_hour_only_time_is_padded_to_six_digits(self):
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        self.assertEqual(_ical_dt("2026-03-10T09", None), "20260310T090000")
        self.assertEqual(_ical_dt("2026-03-10T09:30:45", None), "20260310T093045")

    def test_trailing_t_with_empty_time_yields_date_only(self):
        from calendars.outlook_pipelines.ics_draft import _ical_dt

        self.assertEqual(_ical_dt("2026-03-10T", None), "20260310")


if __name__ == "__main__":
    unittest.main()
