"""Tests for calendars/outlook/commands.py command orchestration: reminders off, settings and scans.

Covers reminders off, list one-offs, settings apply, remove from config and scan classes.
"""

from __future__ import annotations

import argparse
import unittest
from io import StringIO
from unittest.mock import MagicMock, patch


class TestRunOutlookRemindersOff(unittest.TestCase):
    """Tests for run_outlook_reminders_off command."""

    def _make_args(self, **kwargs):
        defaults = {
            "calendar": None,
            "from_date": None,
            "to_date": None,
            "dry_run": False,
            "all_occurrences": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_reminders_off

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_reminders_off(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_reminders_off_request(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_reminders_off

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            calendar="Work",
            from_date="2024-01-01",
            to_date="2024-12-31",
            all_occurrences=True,
        )
        result = run_outlook_reminders_off(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.calendar, "Work")
        self.assertTrue(request.set_off)
        self.assertIsNone(request.minutes)
        self.assertTrue(request.all_occurrences)


class TestRunOutlookListOneOffs(unittest.TestCase):
    """Tests for run_outlook_list_one_offs command."""

    def _make_args(self, **kwargs):
        defaults = {
            "calendar": None,
            "from_date": None,
            "to_date": None,
            "limit": 200,
            "out": None,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_list_one_offs

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_list_one_offs(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_list_request(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_list_one_offs

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            calendar="Personal",
            limit=50,
        )
        result = run_outlook_list_one_offs(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.calendar, "Personal")
        self.assertEqual(request.limit, 50)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_request_with_out_path(self, mock_pipeline, mock_build_svc):
        from pathlib import Path

        from calendars.outlook.commands import run_outlook_list_one_offs

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(out="events.yaml")
        result = run_outlook_list_one_offs(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.out_path, Path("events.yaml"))


class TestRunOutlookSettingsApply(unittest.TestCase):
    """Tests for run_outlook_settings_apply command."""

    def _make_args(self, **kwargs):
        defaults = {
            "config": "settings.yaml",
            "calendar": None,
            "from_date": None,
            "to_date": None,
            "dry_run": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_settings_apply

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_settings_apply(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_settings_request(self, mock_pipeline, mock_build_svc):
        from pathlib import Path

        from calendars.outlook.commands import run_outlook_settings_apply

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            config="cal_settings.yaml",
            calendar="Work",
            from_date="2024-01-01",
            dry_run=True,
        )
        result = run_outlook_settings_apply(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.config_path, Path("cal_settings.yaml"))
        self.assertEqual(request.calendar, "Work")
        self.assertEqual(request.from_date, "2024-01-01")
        self.assertTrue(request.dry_run)


class TestRunOutlookRemoveFromConfig(unittest.TestCase):
    """Tests for run_outlook_remove_from_config command."""

    def _make_args(self, **kwargs):
        defaults = {
            "config": "remove.yaml",
            "calendar": None,
            "subject_only": False,
            "apply": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_remove_from_config

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_remove_from_config(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_remove_request(self, mock_pipeline, mock_build_svc):
        from pathlib import Path

        from calendars.outlook.commands import run_outlook_remove_from_config

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            config="to_remove.yaml",
            calendar="Work",
            subject_only=True,
            apply=True,
        )
        result = run_outlook_remove_from_config(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.config_path, Path("to_remove.yaml"))
        self.assertEqual(request.calendar, "Work")
        self.assertTrue(request.subject_only)
        self.assertTrue(request.apply)


class TestRunOutlookScanClasses(unittest.TestCase):
    """Tests for run_outlook_scan_classes command."""

    def _make_args(self, **kwargs):
        defaults = {
            "from_text": "swim@example.com",
            "calendar": None,
            "days": 60,
            "top": 25,
            "pages": 2,
            "out": None,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_scan_classes

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_scan_classes(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_0_when_no_messages_found(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_scan_classes

        mock_svc = MagicMock()
        mock_svc.search_inbox_messages.return_value = []
        mock_build_svc.return_value = mock_svc
        args = self._make_args()
        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            result = run_outlook_scan_classes(args)
        self.assertEqual(result, 0)
        self.assertIn("No matching messages", mock_stdout.getvalue())

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_0_when_no_schedule_lines_found(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_scan_classes

        mock_svc = MagicMock()
        mock_svc.search_inbox_messages.return_value = ["msg1"]
        mock_svc.get_message.return_value = {
            "subject": "Hello",
            "receivedDateTime": "2024-01-15T10:00:00Z",
            "from": {"emailAddress": {"address": "test@example.com"}},
            "body": {"content": "No schedule info here"},
        }
        mock_build_svc.return_value = mock_svc
        args = self._make_args()
        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            result = run_outlook_scan_classes(args)
        self.assertEqual(result, 0)
        self.assertIn("No schedule-like lines", mock_stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
