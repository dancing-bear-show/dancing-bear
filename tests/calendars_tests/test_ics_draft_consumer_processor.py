"""Tests for IcsDraftProcessor: one-off, all-day, recurring, dry-run, and multi-event plans.

Tests for the ICS draft consumer pipeline.

Covers:
- One-off event with datetime (DTSTART/DTEND with time)
- All-day event (VALUE=DATE)
- Weekly recurring event with RRULE (BYDAY, INTERVAL)
- Default path creates a DRAFT and never sends
- dry-run does not call create_draft_raw
- ICS content is asserted, not just presence"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from calendars.outlook_pipelines.ics_draft import (
    IcsDraftProcessor,
    IcsDraftProducer,
    IcsDraftRequest,
    IcsDraftResult,
    _build_vevent,
)
from core.pipeline import run_pipeline
from tests.calendars_tests.ics_draft_helpers import (
    _fake_gmail_client,
    _make_plan_yaml,
)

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


if __name__ == "__main__":
    unittest.main()
