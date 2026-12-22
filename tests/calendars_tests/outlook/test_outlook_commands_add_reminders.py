"""Tests for calendars/outlook/commands.py command orchestration: add and reminders.

Covers run_outlook_add_recurring, reminders set, service building, mail list, add and dedup.
"""

from __future__ import annotations

import argparse
import unittest
from io import StringIO
from unittest.mock import MagicMock, patch


class TestRunOutlookAddRecurring(unittest.TestCase):
    """Tests for run_outlook_add_recurring validation logic."""

    def _make_args(self, **kwargs):
        """Create an argparse Namespace with defaults."""
        defaults = {
            "subject": "Test Event",
            "start_time": "09:00",
            "end_time": "10:00",
            "repeat": "weekly",
            "range_start": "2024-01-01",
            "until": None,
            "count": None,
            "byday": None,
            "calendar": None,
            "tz": None,
            "interval": 1,
            "body_html": None,
            "location": None,
            "exdates": None,
            "no_reminder": False,
            "reminder_minutes": None,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    def test_requires_until_or_count(self):
        from calendars.outlook.commands import run_outlook_add_recurring

        args = self._make_args(until=None, count=None)
        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            result = run_outlook_add_recurring(args)
        self.assertEqual(result, 2)
        self.assertIn("--until", mock_stdout.getvalue())

    def test_weekly_requires_byday(self):
        from calendars.outlook.commands import run_outlook_add_recurring

        args = self._make_args(repeat="weekly", until="2024-12-31", byday=None)
        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            result = run_outlook_add_recurring(args)
        self.assertEqual(result, 2)
        self.assertIn("--byday", mock_stdout.getvalue())

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_parses_byday_string(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_add_recurring

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            repeat="weekly",
            until="2024-12-31",
            byday="MO,WE,FR",
        )
        result = run_outlook_add_recurring(args)
        self.assertEqual(result, 0)
        # Verify byday was parsed correctly
        call_args = mock_pipeline.call_args
        request = call_args[0][0]
        self.assertEqual(request.params.byday, ["MO", "WE", "FR"])

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_add_recurring

        mock_build_svc.return_value = None
        args = self._make_args(repeat="daily", until="2024-12-31")
        result = run_outlook_add_recurring(args)
        self.assertEqual(result, 1)


class TestRunOutlookRemindersSet(unittest.TestCase):
    """Tests for run_outlook_reminders_set validation logic."""

    def _make_args(self, **kwargs):
        defaults = {
            "calendar": None,
            "from_date": None,
            "to_date": None,
            "dry_run": False,
            "off": False,
            "minutes": None,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_requires_minutes_unless_off(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_reminders_set

        mock_build_svc.return_value = MagicMock()
        args = self._make_args(off=False, minutes=None)
        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            result = run_outlook_reminders_set(args)
        self.assertEqual(result, 2)
        self.assertIn("--minutes", mock_stdout.getvalue())

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_off_flag_does_not_require_minutes(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_reminders_set

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(off=True, minutes=None)
        result = run_outlook_reminders_set(args)
        self.assertEqual(result, 0)

    def _captured_request(self, mock_pipeline):
        """The OutlookRemindersRequest handed to run_pipeline."""
        return mock_pipeline.call_args[0][0]

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_minutes_is_converted_to_int(self, mock_pipeline, mock_build_svc):
        """A string `minutes` is coerced to int on the `--off` absent path.

        Scoped to that path deliberately: with `--off` set the request carries
        minutes=None instead, and with minutes absent the request is never
        built at all (see the two tests either side of this one).

        The string input is not reachable through the CLI — `--minutes` is
        declared `type=int` in src/calendars/cli/main.py, so argparse coerces
        first. The int() call is defensive against direct invocation with a
        hand-built Namespace, which is what this test does.
        """
        from calendars.outlook.commands import run_outlook_reminders_set

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        result = run_outlook_reminders_set(self._make_args(off=False, minutes="15"))
        self.assertEqual(result, 0)
        request = self._captured_request(mock_pipeline)
        self.assertEqual(request.minutes, 15)
        self.assertIsInstance(request.minutes, int)
        self.assertFalse(request.set_off)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_zero_minutes_is_valid_not_missing(self, mock_pipeline, mock_build_svc):
        """0 is falsy but a legitimate value — it must not trip the guard."""
        from calendars.outlook.commands import run_outlook_reminders_set

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        result = run_outlook_reminders_set(self._make_args(off=False, minutes=0))
        self.assertEqual(result, 0)
        self.assertEqual(self._captured_request(mock_pipeline).minutes, 0)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_off_wins_over_supplied_minutes(self, mock_pipeline, mock_build_svc):
        """With --off set, minutes is cleared regardless of what was passed.

        This pairs the two conditions that used to be tested separately: the
        guard and the minutes expression once read `off` independently, so
        int(None) was unreachable only because they happened to agree.
        """
        from calendars.outlook.commands import run_outlook_reminders_set

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        result = run_outlook_reminders_set(self._make_args(off=True, minutes="15"))
        self.assertEqual(result, 0)
        request = self._captured_request(mock_pipeline)
        self.assertIsNone(request.minutes)
        self.assertTrue(request.set_off)


class TestBuildOutlookService(unittest.TestCase):
    """Tests for _build_outlook_service helper."""

    @patch("calendars.outlook.commands.build_outlook_service_from_args")
    def test_returns_none_on_exception(self, mock_build):
        from calendars.outlook.commands import _build_outlook_service

        mock_build.side_effect = Exception("Auth failed")
        args = argparse.Namespace(profile=None)
        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            result = _build_outlook_service(args)
        self.assertIsNone(result)
        self.assertIn("Auth failed", mock_stdout.getvalue())

    @patch("calendars.outlook.commands.build_outlook_service_from_args")
    def test_returns_service_on_success(self, mock_build):
        from calendars.outlook.commands import _build_outlook_service

        mock_svc = MagicMock()
        mock_build.return_value = mock_svc
        args = argparse.Namespace(profile=None)
        result = _build_outlook_service(args)
        self.assertEqual(result, mock_svc)


class TestRunOutlookMailList(unittest.TestCase):
    """Tests for run_outlook_mail_list command."""

    def _make_args(self, **kwargs):
        defaults = {
            "folder": "inbox",
            "top": 5,
            "pages": 1,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_mail_list

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_mail_list(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_request_with_args(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_mail_list

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(folder="sent", top=10, pages=2)
        result = run_outlook_mail_list(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.folder, "sent")
        self.assertEqual(request.top, 10)
        self.assertEqual(request.pages, 2)


class TestRunOutlookAdd(unittest.TestCase):
    """Tests for run_outlook_add command."""

    def _make_args(self, **kwargs):
        defaults = {
            "subject": "Test Event",
            "start": "2024-01-15T09:00:00",
            "end": "2024-01-15T10:00:00",
            "calendar": None,
            "tz": None,
            "body_html": None,
            "all_day": False,
            "location": None,
            "no_reminder": False,
            "reminder_minutes": None,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_event_request(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_add

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            subject="Meeting",
            location="Room A",
            no_reminder=True,
        )
        result = run_outlook_add(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.params.subject, "Meeting")
        self.assertEqual(request.params.location, "Room A")
        self.assertTrue(request.params.no_reminder)


class TestRunOutlookDedup(unittest.TestCase):
    """Tests for run_outlook_dedup command."""

    def _make_args(self, **kwargs):
        defaults = {
            "calendar": None,
            "from_date": None,
            "to_date": None,
            "apply": False,
            "keep_newest": False,
            "prefer_delete_nonstandard": False,
            "delete_standardized": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_passes_dedup_flags(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_dedup

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            apply=True,
            keep_newest=True,
            prefer_delete_nonstandard=True,
        )
        result = run_outlook_dedup(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertTrue(request.apply)
        self.assertTrue(request.keep_newest)
        self.assertTrue(request.prefer_delete_nonstandard)


if __name__ == "__main__":
    unittest.main()
