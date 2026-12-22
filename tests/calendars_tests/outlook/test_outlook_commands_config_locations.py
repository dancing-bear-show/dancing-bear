"""Tests for calendars/outlook/commands.py command orchestration: locations, sharing and config.

Covers locations enrich/update/apply, calendar share, schedule import and add/verify from config.
"""

from __future__ import annotations

import argparse
import unittest
from unittest.mock import MagicMock, patch


class TestRunOutlookLocationsEnrich(unittest.TestCase):
    """Tests for run_outlook_locations_enrich command."""

    def _make_args(self, **kwargs):
        defaults = {
            "calendar": "Work",
            "from_date": None,
            "to_date": None,
            "dry_run": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_enrich_request(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_locations_enrich

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            calendar="Personal",
            from_date="2024-01-01",
            to_date="2024-12-31",
            dry_run=True,
        )
        result = run_outlook_locations_enrich(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.calendar, "Personal")
        self.assertEqual(request.from_date, "2024-01-01")
        self.assertTrue(request.dry_run)


class TestRunOutlookCalendarShare(unittest.TestCase):
    """Tests for run_outlook_calendar_share command."""

    def _make_args(self, **kwargs):
        defaults = {
            "calendar": "Work",
            "recipient": None,
            "role": "write",
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_calendar_share

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_calendar_share(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_share_request(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_calendar_share

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            calendar="Personal",
            recipient="user@example.com",
            role="read",
        )
        result = run_outlook_calendar_share(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.calendar, "Personal")
        self.assertEqual(request.recipient, "user@example.com")
        self.assertEqual(request.role, "read")


class TestRunOutlookScheduleImport(unittest.TestCase):
    """Tests for run_outlook_schedule_import command."""

    def _make_args(self, **kwargs):
        defaults = {
            "source": "schedule.yaml",
            "kind": None,
            "calendar": None,
            "tz": None,
            "until": None,
            "dry_run": False,
            "no_reminder": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_schedule_import

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_schedule_import(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_import_request(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_schedule_import

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            source="classes.yaml",
            kind="recurring",
            calendar="Kids",
            dry_run=True,
            no_reminder=True,
        )
        result = run_outlook_schedule_import(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.source, "classes.yaml")
        self.assertEqual(request.kind, "recurring")
        self.assertEqual(request.calendar, "Kids")
        self.assertTrue(request.dry_run)
        self.assertTrue(request.no_reminder)


class TestRunOutlookAddFromConfig(unittest.TestCase):
    """Tests for run_outlook_add_from_config command."""

    def _make_args(self, **kwargs):
        defaults = {
            "config": "events.yaml",
            "dry_run": False,
            "no_reminder": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_add_from_config

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_add_from_config(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_add_request(self, mock_pipeline, mock_build_svc):
        from pathlib import Path

        from calendars.outlook.commands import run_outlook_add_from_config

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            config="my_events.yaml",
            dry_run=True,
            no_reminder=True,
        )
        result = run_outlook_add_from_config(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.config_path, Path("my_events.yaml"))
        self.assertTrue(request.dry_run)
        self.assertTrue(request.force_no_reminder)


class TestRunOutlookVerifyFromConfig(unittest.TestCase):
    """Tests for run_outlook_verify_from_config command."""

    def _make_args(self, **kwargs):
        defaults = {
            "config": "events.yaml",
            "calendar": None,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_verify_from_config

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_verify_from_config(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_verify_request(self, mock_pipeline, mock_build_svc):
        from pathlib import Path

        from calendars.outlook.commands import run_outlook_verify_from_config

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            config="schedule.yaml",
            calendar="Work",
        )
        result = run_outlook_verify_from_config(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.config_path, Path("schedule.yaml"))
        self.assertEqual(request.calendar, "Work")


class TestRunOutlookUpdateLocations(unittest.TestCase):
    """Tests for run_outlook_update_locations command."""

    def _make_args(self, **kwargs):
        defaults = {
            "config": "locations.yaml",
            "calendar": None,
            "dry_run": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_update_locations

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_update_locations(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_locations_request(self, mock_pipeline, mock_build_svc):
        from pathlib import Path

        from calendars.outlook.commands import run_outlook_update_locations

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            config="locs.yaml",
            calendar="Personal",
            dry_run=True,
        )
        result = run_outlook_update_locations(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertEqual(request.config_path, Path("locs.yaml"))
        self.assertEqual(request.calendar, "Personal")
        self.assertTrue(request.dry_run)


class TestRunOutlookApplyLocations(unittest.TestCase):
    """Tests for run_outlook_apply_locations command."""

    def _make_args(self, **kwargs):
        defaults = {
            "config": "locations.yaml",
            "calendar": None,
            "dry_run": False,
            "all_occurrences": False,
            "profile": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    @patch("calendars.outlook.commands._build_outlook_service")
    def test_returns_1_when_service_fails(self, mock_build_svc):
        from calendars.outlook.commands import run_outlook_apply_locations

        mock_build_svc.return_value = None
        args = self._make_args()
        result = run_outlook_apply_locations(args)
        self.assertEqual(result, 1)

    @patch("calendars.outlook.commands._build_outlook_service")
    @patch("calendars.outlook.commands.run_pipeline")
    def test_creates_apply_request_with_all_occurrences(self, mock_pipeline, mock_build_svc):
        from calendars.outlook.commands import run_outlook_apply_locations

        mock_build_svc.return_value = MagicMock()
        mock_pipeline.return_value = 0
        args = self._make_args(
            all_occurrences=True,
            dry_run=True,
        )
        result = run_outlook_apply_locations(args)
        self.assertEqual(result, 0)
        request = mock_pipeline.call_args[0][0]
        self.assertTrue(request.all_occurrences)
        self.assertTrue(request.dry_run)


if __name__ == "__main__":
    unittest.main()
