"""Tests for the ICS draft consumer pipeline.

Covers:
- One-off event with datetime (DTSTART/DTEND with time)
- All-day event (VALUE=DATE)
- Weekly recurring event with RRULE (BYDAY, INTERVAL)
- Default path creates a DRAFT and never sends
- dry-run does not call create_draft_raw
- ICS content is asserted, not just presence
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from calendars.outlook_pipelines.ics_draft import (
    IcsDraftProcessor,
    IcsDraftProducer,
    IcsDraftRequest,
    IcsDraftResult,
    _build_rrule,
    _build_vcalendar,
    _build_vevent,
)
from core.pipeline import run_pipeline
from tests.fixtures import write_yaml

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_plan_yaml(events: list[dict], tmp_dir: str) -> Path:
    """Write a plan YAML file and return its path."""
    written = write_yaml({"events": events}, dir=tmp_dir, filename="plan.yaml")
    return Path(written)


def _fake_gmail_client(draft_id: str = "draft-abc-123") -> MagicMock:
    """Return a mock GmailClient that records calls to create_draft_raw."""
    client = MagicMock()
    client.create_draft_raw.return_value = {"id": draft_id}
    return client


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


# ---------------------------------------------------------------------------
# Integration tests using IcsDraftProcessor
# ---------------------------------------------------------------------------


class TestIcsDraftProcessorOneOff(unittest.TestCase):
    """A one-off event is processed and ICS content is correct."""

    def _make_request(
        self, config_path: Path, dry_run: bool = True, gmail_client=None
    ) -> IcsDraftRequest:
        return IcsDraftRequest(
            config_path=config_path,
            recipient="test@example.com",
            subject="My Calendar Draft",
            dry_run=dry_run,
            gmail_client=gmail_client,
        )

    def test_one_off_event_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Doctor Appointment",
                        "start": "2026-09-20T14:00:00",
                        "end": "2026-09-20T15:00:00",
                    }
                ],
                tmp,
            )
            req = self._make_request(plan, dry_run=True)
            processor = IcsDraftProcessor()
            env = processor.process(req)

        self.assertTrue(env.ok(), env.diagnostics)
        result: IcsDraftResult = env.payload
        self.assertEqual(result.event_count, 1)
        self.assertIsNone(result.draft_id)  # dry-run: no draft created
        self.assertIn("BEGIN:VCALENDAR", result.ics_payload)
        self.assertIn("SUMMARY:Doctor Appointment", result.ics_payload)
        self.assertIn("DTSTART:", result.ics_payload)

    def test_one_off_event_creates_draft(self):
        gmail = _fake_gmail_client("draft-111")
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Doctor Appointment",
                        "start": "2026-09-20T14:00:00",
                        "end": "2026-09-20T15:00:00",
                    }
                ],
                tmp,
            )
            req = self._make_request(plan, dry_run=False, gmail_client=gmail)
            processor = IcsDraftProcessor()
            env = processor.process(req)

        self.assertTrue(env.ok(), env.diagnostics)
        result: IcsDraftResult = env.payload
        self.assertEqual(result.draft_id, "draft-111")
        self.assertEqual(result.event_count, 1)

        # create_draft_raw was called exactly once, never send_message_raw
        gmail.create_draft_raw.assert_called_once()
        gmail.send_message_raw.assert_not_called()

    def test_default_path_never_sends(self):
        """Default (non-dry-run) path must call create_draft_raw only, never any send path."""
        gmail = _fake_gmail_client()
        # Ensure no "send" attribute is called; MagicMock records all calls
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Team Sync",
                        "start": "2026-10-01T10:00:00",
                        "end": "2026-10-01T10:30:00",
                    }
                ],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="team@example.com",
                subject="Team Sync ICS",
                dry_run=False,
                gmail_client=gmail,
            )
            processor = IcsDraftProcessor()
            env = processor.process(req)

        self.assertTrue(env.ok(), env.diagnostics)
        gmail.create_draft_raw.assert_called_once()
        # Verify send was never invoked
        self.assertEqual(gmail.send_message_raw.call_count, 0)


class TestIcsDraftProcessorAllDay(unittest.TestCase):
    """All-day events use VALUE=DATE in DTSTART/DTEND."""

    def test_all_day_event_ics(self):
        gmail = _fake_gmail_client()
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [{"subject": "Public Holiday", "start": "2026-12-25", "end": "2026-12-26"}],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="user@example.com",
                subject="Holidays",
                dry_run=False,
                gmail_client=gmail,
            )
            processor = IcsDraftProcessor()
            env = processor.process(req)

        self.assertTrue(env.ok(), env.diagnostics)
        result: IcsDraftResult = env.payload
        self.assertIn("DTSTART;VALUE=DATE:20261225", result.ics_payload)
        self.assertIn("DTEND;VALUE=DATE:20261226", result.ics_payload)
        self.assertNotIn("RRULE:", result.ics_payload)


class TestIcsDraftProcessorRecurring(unittest.TestCase):
    """Weekly recurring events produce a correct RRULE including BYDAY and INTERVAL."""

    def test_weekly_recurring_rrule(self):
        gmail = _fake_gmail_client("draft-weekly-001")
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Swim Kids 3",
                        "repeat": "weekly",
                        "interval": 2,
                        "byday": ["MO", "WE"],
                        "start_time": "17:00",
                        "end_time": "17:30",
                        "tz": "America/Toronto",
                        "range": {"start_date": "2026-09-07", "until": "2026-12-14"},
                        "location": "Elgin West Community Centre",
                    }
                ],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="family@example.com",
                subject="Swim Schedule",
                dry_run=False,
                gmail_client=gmail,
            )
            processor = IcsDraftProcessor()
            env = processor.process(req)

        self.assertTrue(env.ok(), env.diagnostics)
        result: IcsDraftResult = env.payload
        ics = result.ics_payload

        # RRULE must contain all three parts
        self.assertIn("RRULE:FREQ=WEEKLY", ics)
        self.assertIn("INTERVAL=2", ics)
        self.assertIn("BYDAY=MO,WE", ics)
        self.assertIn("UNTIL=20261214T235959Z", ics)

        # DTSTART should include timezone
        self.assertIn("TZID=America/Toronto:", ics)

        # Location
        self.assertIn("LOCATION:Elgin West Community Centre", ics)

        # Draft was created, not sent
        gmail.create_draft_raw.assert_called_once()
        gmail.send_message_raw.assert_not_called()
        self.assertEqual(result.draft_id, "draft-weekly-001")

    def test_weekly_byday_maps_directly(self):
        """byday codes (MO, WE) are RRULE's own convention — must not be transformed."""
        nev = {
            "subject": "Test",
            "repeat": "weekly",
            "byday": ["MO", "WE", "FR"],
            "range": {"start_date": "2026-09-01"},
            "start_time": "09:00",
            "end_time": "10:00",
        }
        vevent = _build_vevent(nev)
        text = "\n".join(vevent)
        # Codes must appear exactly as provided — uppercase 2-char RRULE codes
        self.assertIn("BYDAY=MO,WE,FR", text)


class TestIcsDraftDryRun(unittest.TestCase):
    """dry-run must print intent but must NOT call create_draft_raw."""

    def test_dry_run_does_not_create_draft(self):
        gmail = _fake_gmail_client()
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Dry Run Event",
                        "start": "2026-11-01T09:00:00",
                        "end": "2026-11-01T10:00:00",
                    }
                ],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="nobody@example.com",
                subject="Dry Run",
                dry_run=True,
                gmail_client=gmail,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                processor = IcsDraftProcessor()
                env = processor.process(req)

        self.assertTrue(env.ok(), env.diagnostics)
        self.assertIsNone(env.payload.draft_id)
        # create_draft_raw must NOT have been called
        gmail.create_draft_raw.assert_not_called()
        output = buf.getvalue()
        self.assertIn("[dry-run]", output)

    def test_dry_run_without_gmail_client_is_ok(self):
        """dry-run with gmail_client=None must succeed (no auth needed)."""
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "No-Auth Dry Run",
                        "start": "2026-11-02T08:00:00",
                        "end": "2026-11-02T09:00:00",
                    }
                ],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="nobody@example.com",
                subject="No-Auth",
                dry_run=True,
                gmail_client=None,
            )
            processor = IcsDraftProcessor()
            env = processor.process(req)

        self.assertTrue(env.ok(), env.diagnostics)
        self.assertIsNone(env.payload.draft_id)


class TestIcsDraftRunPipeline(unittest.TestCase):
    """Smoke test via the run_pipeline entrypoint."""

    def test_run_pipeline_returns_zero_on_success(self):
        gmail = _fake_gmail_client()
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Pipeline Test",
                        "start": "2026-09-30T10:00:00",
                        "end": "2026-09-30T11:00:00",
                    }
                ],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="ops@example.com",
                subject="Pipeline Test Draft",
                dry_run=False,
                gmail_client=gmail,
            )
            exit_code = run_pipeline(req, IcsDraftProcessor, IcsDraftProducer)

        self.assertEqual(exit_code, 0)

    def test_run_pipeline_dry_run_returns_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Dry Pipeline",
                        "start": "2026-09-30T10:00:00",
                        "end": "2026-09-30T11:00:00",
                    }
                ],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="ops@example.com",
                subject="Dry Run",
                dry_run=True,
                gmail_client=None,
            )
            exit_code = run_pipeline(req, IcsDraftProcessor, IcsDraftProducer)

        self.assertEqual(exit_code, 0)


class TestIcsDraftMultipleEvents(unittest.TestCase):
    """Multiple events produce multiple VEVENT blocks."""

    def test_multiple_events_count(self):
        gmail = _fake_gmail_client()
        with tempfile.TemporaryDirectory() as tmp:
            plan = _make_plan_yaml(
                [
                    {
                        "subject": "Event A",
                        "start": "2026-09-01T09:00:00",
                        "end": "2026-09-01T10:00:00",
                    },
                    {
                        "subject": "Event B",
                        "start": "2026-09-02T09:00:00",
                        "end": "2026-09-02T10:00:00",
                    },
                    {
                        "subject": "Event C",
                        "start": "2026-09-03T09:00:00",
                        "end": "2026-09-03T10:00:00",
                    },
                ],
                tmp,
            )
            req = IcsDraftRequest(
                config_path=plan,
                recipient="user@example.com",
                subject="Multi Event",
                dry_run=False,
                gmail_client=gmail,
            )
            processor = IcsDraftProcessor()
            env = processor.process(req)

        self.assertTrue(env.ok())
        result: IcsDraftResult = env.payload
        self.assertEqual(result.event_count, 3)
        self.assertEqual(result.ics_payload.count("BEGIN:VEVENT"), 3)
        self.assertIn("SUMMARY:Event A", result.ics_payload)
        self.assertIn("SUMMARY:Event B", result.ics_payload)
        self.assertIn("SUMMARY:Event C", result.ics_payload)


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


class TestDryRunPrintsFullIcs(unittest.TestCase):
    """Dry-run must print the whole calendar, not a truncated head.

    It previously printed ics_text[:500], which the README contradicted
    ("--dry-run prints the ICS"). More importantly a truncated body defeats the
    point: the VEVENTs after the first are exactly what a human needs to check
    before a draft is created.
    """

    def test_dry_run_output_contains_every_vevent_and_the_terminator(self):
        proc = IcsDraftProcessor()
        events = [
            {
                "subject": f"Event {n}",
                "start": f"2026-0{n}-01T09:00:00",
                "end": f"2026-0{n}-01T10:00:00",
            }
            for n in range(1, 6)
        ]
        request = IcsDraftRequest(
            config_path="plan.yaml",
            recipient="a@b.com",
            subject="S",
            dry_run=True,
            gmail_client=None,
        )
        buf = io.StringIO()
        with patch.object(proc, "_load_events", return_value=events), redirect_stdout(buf):
            result = proc._process_safe(request)
        out = buf.getvalue()

        # Every event must appear, not just those inside the first 500 chars.
        for n in range(1, 6):
            self.assertIn(f"SUMMARY:Event {n}", out)
        self.assertEqual(out.count("BEGIN:VEVENT"), 5)
        # The calendar must be printed to completion.
        self.assertIn("END:VCALENDAR", out)
        self.assertNotIn("first 500 chars", out)
        # And the payload itself is unchanged by how it is displayed.
        self.assertEqual(result.event_count, 5)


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


class TestGmailClientWiring(unittest.TestCase):
    """The non-dry-run path must build a client that can actually create a draft.

    Regression test: run_outlook_ics_draft originally used
    build_gmail_service_from_args, which returns calendars.gmail_service.GmailService
    — a read-only scan wrapper with no create_draft_raw. The command therefore
    raised AttributeError on every real run while passing every --dry-run test,
    because dry-run never touches the client.
    """

    def test_gmail_service_lacks_create_draft_raw(self):
        """Pin the reason the old wiring was wrong, so it cannot silently return."""
        from calendars.gmail_service import GmailService

        self.assertFalse(
            hasattr(GmailService, "create_draft_raw"),
            "If GmailService gains create_draft_raw, revisit run_outlook_ics_draft",
        )

    def test_non_dry_run_without_client_fails_loudly(self):
        """dry_run=False with no client raises rather than silently doing nothing.

        This is the other half of the wiring bug: if the client fails to build,
        the run must stop, not produce a success envelope having created no draft.
        """
        request = IcsDraftRequest(
            config_path="plan.yaml",
            recipient="a@b.com",
            subject="S",
            dry_run=False,
            gmail_client=None,
        )
        proc = IcsDraftProcessor()
        with patch.object(
            proc,
            "_load_events",
            return_value=[
                {"subject": "X", "start": "2026-05-01T09:00:00", "end": "2026-05-01T10:00:00"}
            ],
        ):
            with self.assertRaises(ValueError) as ctx:
                proc._process_safe(request)
        self.assertIn("gmail_client is required", str(ctx.exception))

    def test_non_dry_run_builds_a_draft_capable_client(self):
        """The client handed to the processor must expose create_draft_raw."""
        import argparse

        from calendars.outlook import commands

        captured = {}

        def _capture(request, _proc, _prod):
            captured["client"] = request.gmail_client
            return 0

        args = argparse.Namespace(
            config="plan.yaml",
            recipient="a@b.com",
            subject="S",
            dry_run=False,
            profile=None,
            credentials=None,
            token=None,
            cache=None,
        )
        fake_client = MagicMock()
        with (
            patch("mail.gmail_api.GmailClient", return_value=fake_client),
            patch("core.auth.resolve_gmail_credentials", return_value=("c.json", "t.json")),
            patch.object(commands, "run_pipeline", side_effect=_capture),
        ):
            rc = commands.run_outlook_ics_draft(args)

        self.assertEqual(rc, 0)
        self.assertIs(captured["client"], fake_client)
        fake_client.authenticate.assert_called_once()

    def test_dry_run_builds_no_client_at_all(self):
        """--dry-run must not construct or authenticate any Gmail client."""
        import argparse

        from calendars.outlook import commands

        captured = {}

        def _capture(request, _proc, _prod):
            captured["client"] = request.gmail_client
            return 0

        args = argparse.Namespace(
            config="plan.yaml",
            recipient="a@b.com",
            subject="S",
            dry_run=True,
            profile=None,
            credentials=None,
            token=None,
            cache=None,
        )
        with (
            patch("mail.gmail_api.GmailClient") as client_cls,
            patch.object(commands, "run_pipeline", side_effect=_capture),
        ):
            commands.run_outlook_ics_draft(args)

        self.assertIsNone(captured["client"])
        client_cls.assert_not_called()


class TestGmailServiceFromArgs(unittest.TestCase):
    """GmailService.from_args() wraps whatever the provider factory returns.

    Regression coverage for the read-only scan wrapper alongside
    TestGmailClientWiring above: from_args is what CLI parsers actually call
    to build a GmailService, but nothing previously drove it directly.
    """

    def test_from_args_wraps_provider_from_factory(self):
        """Success path: the built service wraps the exact provider returned."""
        import argparse

        from calendars.gmail_service import GmailService

        sentinel_provider = object()
        args = argparse.Namespace(profile="mail.gmail_personal")
        with patch(
            "mail.utils.cli_helpers.gmail_provider_from_args",
            return_value=sentinel_provider,
        ):
            service = GmailService.from_args(args)

        self.assertIsInstance(service, GmailService)
        self.assertIs(service.provider, sentinel_provider)

    def test_from_args_propagates_provider_factory_error(self):
        """Failure path: an error building the provider is not swallowed."""
        import argparse

        from calendars.gmail_service import GmailService

        args = argparse.Namespace(profile="missing.profile")
        with patch(
            "mail.utils.cli_helpers.gmail_provider_from_args",
            side_effect=RuntimeError("no credentials profile"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                GmailService.from_args(args)

        self.assertIn("no credentials profile", str(ctx.exception))


class TestCLIIcsDraftCommand(unittest.TestCase):
    """`outlook ics-draft` is reachable through the real parser with correct dests."""

    def test_ics_draft_command_registered(self):
        from calendars.cli.main import app

        parser = app.build_parser()
        args = parser.parse_args(
            ["outlook", "ics-draft", "--config", "plan.yaml", "--recipient", "a@b.com"]
        )
        self.assertEqual(args.config, "plan.yaml")
        self.assertEqual(args.recipient, "a@b.com")
        self.assertEqual(args.subject, "Calendar Plan")
        self.assertFalse(args.dry_run)

    def test_ics_draft_requires_config_and_recipient(self):
        """Both --config and --recipient are required; omitting them exits non-zero."""
        from calendars.cli.main import app

        parser = app.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["outlook", "ics-draft"])


class TestIcsDraftProcessSadPaths(unittest.TestCase):
    """process() converts failures into error envelopes instead of raising."""

    _EVENT = {"subject": "X", "start": "2026-05-01T09:00:00", "end": "2026-05-01T10:00:00"}

    def _request(self, dry_run=False, gmail_client=None) -> IcsDraftRequest:
        return IcsDraftRequest(
            config_path=Path("plan.yaml"),
            recipient="a@b.com",
            subject="S",
            dry_run=dry_run,
            gmail_client=gmail_client,
        )

    def test_process_config_without_events_returns_error_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            written = write_yaml({"other": []}, dir=tmp, filename="plan.yaml")
            req = self._request(dry_run=True)
            req.config_path = Path(written)
            env = IcsDraftProcessor().process(req)

        self.assertFalse(env.ok())
        self.assertEqual(env.diagnostics["message"], "Config must contain events: [] list")

    def test_process_non_dry_run_without_client_returns_error_envelope(self):
        proc = IcsDraftProcessor()
        with patch.object(proc, "_load_events", return_value=[self._EVENT]):
            env = proc.process(self._request(dry_run=False, gmail_client=None))

        self.assertFalse(env.ok())
        self.assertEqual(env.diagnostics["message"], "gmail_client is required when dry_run=False")

    def test_process_draft_creation_failure_returns_error_envelope(self):
        gmail = _fake_gmail_client()
        gmail.create_draft_raw.side_effect = RuntimeError("quota exceeded")
        proc = IcsDraftProcessor()
        with patch.object(proc, "_load_events", return_value=[self._EVENT]):
            env = proc.process(self._request(gmail_client=gmail))

        self.assertFalse(env.ok())
        self.assertEqual(env.diagnostics["message"], "quota exceeded")
        gmail.create_draft_raw.assert_called_once()

    def test_process_empty_api_result_yields_no_draft_id(self):
        gmail = _fake_gmail_client()
        gmail.create_draft_raw.return_value = None
        proc = IcsDraftProcessor()
        with patch.object(proc, "_load_events", return_value=[self._EVENT]):
            env = proc.process(self._request(gmail_client=gmail))

        self.assertTrue(env.ok(), env.diagnostics)
        self.assertIsNone(env.payload.draft_id)
        self.assertEqual(env.payload.event_count, 1)

    def test_process_skips_non_dict_events(self):
        proc = IcsDraftProcessor()
        with (
            patch.object(proc, "_load_events", return_value=["junk", 42, self._EVENT]),
            redirect_stdout(io.StringIO()),
        ):
            env = proc.process(self._request(dry_run=True))

        self.assertTrue(env.ok(), env.diagnostics)
        self.assertEqual(env.payload.event_count, 1)
        self.assertEqual(env.payload.ics_payload.count("BEGIN:VEVENT"), 1)

    def test_process_empty_events_list_yields_zero_events(self):
        proc = IcsDraftProcessor()
        with patch.object(proc, "_load_events", return_value=[]), redirect_stdout(io.StringIO()):
            env = proc.process(self._request(dry_run=True))

        self.assertTrue(env.ok(), env.diagnostics)
        self.assertEqual(env.payload.event_count, 0)
        self.assertNotIn("BEGIN:VEVENT", env.payload.ics_payload)


class TestRunOutlookIcsDraftSadPaths(unittest.TestCase):
    """run_outlook_ics_draft returns non-zero on client or config failures."""

    def _args(self, config="plan.yaml", dry_run=False):
        import argparse

        return argparse.Namespace(
            config=config,
            recipient="a@b.com",
            subject="S",
            dry_run=dry_run,
            profile=None,
            credentials=None,
            token=None,
            cache=None,
        )

    def test_credential_resolution_failure_returns_one_without_running_pipeline(self):
        from calendars.outlook import commands

        buf = io.StringIO()
        with (
            patch("core.auth.resolve_gmail_credentials", side_effect=RuntimeError("no profile")),
            patch.object(commands, "run_pipeline") as pipeline,
            redirect_stdout(buf),
        ):
            rc = commands.run_outlook_ics_draft(self._args())

        self.assertEqual(rc, 1)
        self.assertIn("Failed to build Gmail client: no profile", buf.getvalue())
        pipeline.assert_not_called()

    def test_authentication_failure_returns_one_without_running_pipeline(self):
        from calendars.outlook import commands

        fake_client = MagicMock()
        fake_client.authenticate.side_effect = RuntimeError("token expired")
        buf = io.StringIO()
        with (
            patch("mail.gmail_api.GmailClient", return_value=fake_client),
            patch("core.auth.resolve_gmail_credentials", return_value=("c.json", "t.json")),
            patch.object(commands, "run_pipeline") as pipeline,
            redirect_stdout(buf),
        ):
            rc = commands.run_outlook_ics_draft(self._args())

        self.assertEqual(rc, 1)
        self.assertIn("token expired", buf.getvalue())
        pipeline.assert_not_called()

    def test_invalid_plan_config_returns_nonzero_exit(self):
        from calendars.outlook import commands

        with tempfile.TemporaryDirectory() as tmp:
            written = write_yaml({"other": []}, dir=tmp, filename="plan.yaml")
            with redirect_stdout(io.StringIO()), patch("sys.stderr", new=io.StringIO()):
                rc = commands.run_outlook_ics_draft(self._args(config=written, dry_run=True))

        self.assertEqual(rc, 2)


class TestBuildVeventEdgeCases(unittest.TestCase):
    """_build_vevent degrades predictably on sparse or unsupported input."""

    def test_missing_subject_falls_back_to_untitled(self):
        lines = _build_vevent({"start": "2026-09-15T10:00:00", "end": "2026-09-15T11:00:00"})
        self.assertIn("SUMMARY:Untitled", lines)

    def test_unsupported_repeat_value_emits_no_rrule(self):
        lines = _build_vevent(
            {
                "subject": "Yearly",
                "repeat": "yearly",
                "start_time": "09:00",
                "end_time": "10:00",
                "range": {"start_date": "2026-01-01"},
            }
        )
        self.assertFalse([x for x in lines if x.startswith("RRULE")])

    def test_recurring_without_start_date_emits_no_dtstart(self):
        lines = _build_vevent({"subject": "Floating", "repeat": "daily", "start_time": "09:00"})
        self.assertFalse([x for x in lines if x.startswith(("DTSTART", "DTEND"))])
        self.assertIn("RRULE:FREQ=DAILY", lines)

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

    def test_non_string_exdate_raises_attribute_error(self):
        with self.assertRaises(AttributeError):
            _build_vevent(
                {
                    "subject": "Bad",
                    "start": "2026-09-15T10:00:00",
                    "end": "2026-09-15T11:00:00",
                    "exdates": [20261006],
                }
            )


if __name__ == "__main__":
    unittest.main()
