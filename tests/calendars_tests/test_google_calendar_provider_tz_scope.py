"""Unit tests for GoogleCalendarProvider timezone resolution and OAuth scopes.

Covers:
- Timezone resolution for timed and all-day events
- Scope regression: calendar scope present in SCOPES
- Stale-scope detection: stored token missing calendar scope -> clear message
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

from tests.calendars_tests.google_calendar_provider_helpers import _FakeSvc


class TestTimezoneResolution(unittest.TestCase):
    """_resolve_tz resolution order: event.tz > calendar API > America/Toronto fallback.

    The bug: ``event.tz or "UTC"`` silently shifted non-UTC users' events.
    These tests guard the corrected resolution order on the insert/write path.
    """

    def _provider(self, calendar_tz: str | None = "America/Vancouver") -> tuple[Any, Any]:
        """Return (provider, svc) with an optional calendar timezone lookup stub."""
        from calendars.importer.google_provider import GoogleCalendarProvider

        svc = _FakeSvc(_calendar_tz=calendar_tz)
        return GoogleCalendarProvider(svc=svc, calendar_id="primary"), svc

    # ------------------------------------------------------------------
    # Explicit event.tz wins
    # ------------------------------------------------------------------

    def test_explicit_event_tz_is_used(self) -> None:
        """event.tz, when set, takes priority over any calendar lookup."""
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider(calendar_tz="America/Vancouver")
        event = CalendarEvent(
            id="",
            subject="Meeting",
            start="2026-09-01T10:00:00",
            end="2026-09-01T11:00:00",
            calendar="primary",
            tz="America/New_York",
        )
        provider.add_event(event)
        _, body = svc.inserted[0]
        self.assertEqual(body["start"]["timeZone"], "America/New_York")
        self.assertEqual(body["end"]["timeZone"], "America/New_York")

    def test_explicit_event_tz_is_used_even_when_calendar_api_differs(self) -> None:
        """Caller's tz is not overridden by the calendar API result."""
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider(calendar_tz="Europe/London")
        event = CalendarEvent(
            id="",
            subject="Standup",
            start="2026-09-02T14:00:00",
            end="2026-09-02T14:30:00",
            calendar="primary",
            tz="America/Toronto",
        )
        provider.add_event(event)
        _, body = svc.inserted[0]
        self.assertEqual(body["start"]["timeZone"], "America/Toronto")

    # ------------------------------------------------------------------
    # Calendar API lookup when event.tz is absent
    # ------------------------------------------------------------------

    def test_absent_tz_resolves_calendar_api(self) -> None:
        """When event.tz is None the calendar's own timezone is used."""
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider(calendar_tz="America/Vancouver")
        event = CalendarEvent(
            id="",
            subject="Yoga",
            start="2026-09-03T07:00:00",
            end="2026-09-03T08:00:00",
            calendar="primary",
            # tz intentionally omitted — CalendarEvent.tz defaults to None
        )
        provider.add_event(event)
        _, body = svc.inserted[0]
        self.assertEqual(body["start"]["timeZone"], "America/Vancouver")

    def test_calendar_api_is_called_only_once(self) -> None:
        """The calendar timezone lookup is cached — not repeated per event."""
        from calendars.gmail_types import CalendarEvent

        provider, _svc = self._provider(calendar_tz="America/Chicago")
        call_count = [0]
        original = _svc.get_calendar_timezone

        def _counting(cal_id: str) -> str | None:
            call_count[0] += 1
            return original(cal_id)

        _svc.get_calendar_timezone = _counting

        for i in range(3):
            event = CalendarEvent(
                id="",
                subject=f"Event {i}",
                start="2026-09-01T10:00:00",
                end="2026-09-01T11:00:00",
                calendar="primary",
            )
            provider.add_event(event)

        self.assertEqual(call_count[0], 1, "get_calendar_timezone must be called at most once")

    # ------------------------------------------------------------------
    # Fallback when calendar API returns nothing
    # ------------------------------------------------------------------

    def test_fallback_when_calendar_api_returns_none(self) -> None:
        """When the API returns None, fall back to America/Toronto — not UTC."""
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider(calendar_tz=None)
        event = CalendarEvent(
            id="",
            subject="Fallback Event",
            start="2026-09-04T17:00:00",
            end="2026-09-04T18:00:00",
            calendar="primary",
        )
        provider.add_event(event)
        _, body = svc.inserted[0]
        self.assertEqual(body["start"]["timeZone"], "America/Toronto")

    # ------------------------------------------------------------------
    # Regression guard: UTC must NOT appear when calendar is non-UTC and
    # event.tz is unset — this is the exact defect from PR #254.
    # ------------------------------------------------------------------

    def test_no_utc_default_for_non_utc_calendar(self) -> None:
        """Regression: body timeZone must not be UTC when calendar is non-UTC and event.tz is unset.

        This is the exact defect from PR #254: ``event.tz or "UTC"`` shifted a
        5:00 pm America/Toronto event to 9:00 pm UTC in the stored calendar.
        """
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider(calendar_tz="America/Toronto")
        event = CalendarEvent(
            id="",
            subject="Doctor Appointment",
            start="2026-10-01T17:00:00",
            end="2026-10-01T17:30:00",
            calendar="primary",
            # tz is unset — this was the bug trigger
        )
        provider.add_event(event)
        _, body = svc.inserted[0]
        self.assertNotEqual(
            body["start"]["timeZone"],
            "UTC",
            "body timeZone must not be UTC when the calendar is America/Toronto and event.tz is unset",
        )
        self.assertEqual(body["start"]["timeZone"], "America/Toronto")

    # ------------------------------------------------------------------
    # All-day branch stays timezone-free
    # ------------------------------------------------------------------

    def test_all_day_event_has_no_timezone(self) -> None:
        """All-day events use date (not dateTime) and must have no timeZone field."""
        from calendars.gmail_types import CalendarEvent

        provider, svc = self._provider(calendar_tz="America/Toronto")
        event = CalendarEvent(
            id="",
            subject="Holiday",
            start="2026-12-25",
            end="2026-12-25",
            calendar="primary",
        )
        provider.add_event(event)
        _, body = svc.inserted[0]
        # All-day uses the date key, not dateTime
        self.assertIn("date", body["start"])
        self.assertNotIn("timeZone", body["start"])
        self.assertNotIn("dateTime", body["start"])
        self.assertIn("date", body["end"])
        self.assertNotIn("timeZone", body["end"])


def _scopes() -> list[str]:
    from mail.gmail_api import SCOPES

    return list(SCOPES)


def _write_token(scopes: list[str]) -> str:
    """Write a temp token file recording ``scopes``; return its path."""
    token_data = {
        "token": "fake_access_token",
        "refresh_token": "fake_refresh_token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake_client_id",
        "client_secret": "fake_client_secret",
        "scopes": scopes,
        "expiry": "2099-01-01T00:00:00Z",
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(token_data, f)
        return f.name


class TestScopeRegression(unittest.TestCase):
    """Verify that the calendar scope is present in SCOPES and stale detection works."""

    def test_calendar_scope_in_scopes(self) -> None:
        from mail.gmail_api import SCOPES

        self.assertIn(
            "https://www.googleapis.com/auth/calendar",
            SCOPES,
            "Calendar scope must be present in mail.gmail_api.SCOPES",
        )

    def test_stale_scope_records_missing_and_authenticate_raises(self) -> None:
        """_load_token records the missing scopes; authenticate() raises.

        It does not print — the message a user sees comes from the AuthError
        hint raised by authenticate(). Naming the test for printing would
        misdescribe the contract and make a failure harder to read.
        """
        from mail.gmail_api import GmailClient

        stale_scopes = [s for s in _scopes() if s != "https://www.googleapis.com/auth/calendar"]
        token_path = _write_token(stale_scopes)

        try:
            client = GmailClient(credentials_path="/dev/null", token_path=token_path)

            # Use the REAL google.oauth2 Credentials here. Mocking it and
            # hand-setting mock_creds.scopes to the stale list manufactures
            # behaviour the library does not have: from_authorized_user_file
            # sets creds.scopes to the SCOPES argument it is given, NOT to what
            # the file records. A mocked version of this test passes against an
            # implementation that reads creds.scopes and can therefore never
            # detect a missing scope — which is exactly the bug it missed.
            result = client._load_token()

            self.assertIsNone(result, "_load_token must return None for stale scopes")
            self.assertIn(
                "https://www.googleapis.com/auth/calendar",
                getattr(client, "_stale_scopes", []),
                "_load_token must record which scopes are missing",
            )

            # Returning None is not enough on its own: authenticate() cannot
            # tell "no token" from "stale token" by that signal alone, and
            # would open a browser for both. The default path must hard-stop.
            from core.cli_errors import AuthError

            with self.assertRaises(AuthError) as ctx:
                client.authenticate()
            self.assertIn("calendar", str(ctx.exception).lower())
        finally:
            os.unlink(token_path)

    def test_stale_scope_does_not_launch_browser_by_default(self) -> None:
        """A non-auth command must never be ambushed by a consent screen."""
        stale = [s for s in _scopes() if s != "https://www.googleapis.com/auth/calendar"]
        token_path = _write_token(stale)
        try:
            from core.cli_errors import AuthError
            from mail.gmail_api import GmailClient

            client = GmailClient(credentials_path="/dev/null", token_path=token_path)
            with patch.object(GmailClient, "_run_auth_flow_and_save") as flow:
                with self.assertRaises(AuthError):
                    client.authenticate()
            flow.assert_not_called()
        finally:
            os.unlink(token_path)

    def test_explicit_auth_entrypoint_may_re_consent(self) -> None:
        """`mail auth` opts in, so re-consent stays possible."""
        stale = [s for s in _scopes() if s != "https://www.googleapis.com/auth/calendar"]
        token_path = _write_token(stale)
        try:
            from mail.gmail_api import GmailClient

            client = GmailClient(credentials_path="/dev/null", token_path=token_path)
            with patch.object(GmailClient, "_run_auth_flow_and_save") as flow:
                with patch("mail.gmail_api.build"):
                    client.authenticate(allow_interactive=True)
            flow.assert_called_once()
        finally:
            os.unlink(token_path)

    def test_missing_token_file_no_warning(self) -> None:
        """A token file that does not exist at all is a first-time-auth case — no warning."""
        from mail.gmail_api import GmailClient

        client = GmailClient(credentials_path="/dev/null", token_path="/nonexistent/token.json")  # nosec B106 - deliberately nonexistent path, not a credential; this is the first-time-auth case

        buf = io.StringIO()
        with patch("sys.stdout", buf):
            result = client._load_token()

        self.assertIsNone(result)
        self.assertEqual(buf.getvalue(), "", "No warning for missing token file (first-time auth)")


if __name__ == "__main__":
    unittest.main()
