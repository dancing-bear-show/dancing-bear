"""Tests for the export producer, get_event, and the export-plan CLI command.

Unit tests for the Outlook export-plan pipeline (export.py)."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch


class TestOutlookExportProducer(unittest.TestCase):
    """Tests for OutlookExportProducer output behaviour."""

    def _make_result(self, events=None, skipped=None, dry_run=False, verbose=False, out_path=None):
        from calendars.outlook_pipelines.export import OutlookExportResult

        return OutlookExportResult(
            events=events or [],
            skipped=skipped or [],
            out_path=out_path,
            dry_run=dry_run,
            verbose=verbose,
        )

    def test_verbose_reports_reasons_without_leaking_subject_or_ids(self):
        """--verbose explains skips but must not print subjects or Graph object ids."""
        import io

        from calendars.outlook_pipelines.export import OutlookExportProducer
        from core.pipeline import ResultEnvelope

        result = self._make_result(
            events=[],
            skipped=[
                {
                    "seriesMasterId": "AAMkAG-secret-master-id",
                    "subject": "Oncologist follow-up",
                    "pattern_type": "relativeMonthly",
                    "reason": "unsupported_pattern",
                }
            ],
            verbose=True,
        )
        envelope = ResultEnvelope(status="success", payload=result)

        captured = io.StringIO()
        with patch("sys.stdout", captured):
            OutlookExportProducer().produce(envelope)
        output = captured.getvalue()

        # The reason is actionable and must be shown.
        self.assertIn("unsupported_pattern", output)
        self.assertIn("relativeMonthly", output)
        # The subject and the Graph id must never reach the console.
        self.assertNotIn("Oncologist follow-up", output)
        self.assertNotIn("AAMkAG-secret-master-id", output)

    def test_prints_count_summary(self):
        import io

        from calendars.outlook_pipelines.export import OutlookExportProducer
        from core.pipeline import ResultEnvelope

        result = self._make_result(events=[{"subject": "X"}], skipped=[])
        envelope = ResultEnvelope(status="success", payload=result)
        producer = OutlookExportProducer()

        captured = io.StringIO()
        with patch("sys.stdout", captured):
            producer.produce(envelope)

        output = captured.getvalue()
        self.assertIn("Exported 1 events", output)
        self.assertIn("skipped 0", output)

    def test_dry_run_does_not_write_file(self):
        import io
        import tempfile

        from calendars.outlook_pipelines.export import OutlookExportProducer
        from core.pipeline import ResultEnvelope

        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "plan.yaml"
            result = self._make_result(events=[{"subject": "X"}], dry_run=True, out_path=out)
            envelope = ResultEnvelope(status="success", payload=result)

            captured = io.StringIO()
            with patch("sys.stdout", captured):
                OutlookExportProducer().produce(envelope)

            self.assertFalse(out.exists(), "dry_run must not create the file")
            self.assertIn("dry-run", captured.getvalue())


class TestGetEventMethod(unittest.TestCase):
    """Tests for the new get_event method on OutlookCalendarMixin."""

    def test_get_event_returns_json_on_200(self):
        from unittest.mock import MagicMock, patch

        from core.outlook.calendar import OutlookCalendarMixin

        mixin = OutlookCalendarMixin.__new__(OutlookCalendarMixin)
        mixin._headers = MagicMock(return_value={"Authorization": "Bearer tok"})
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {"id": "evt1", "subject": "Test"}

        with patch("core.outlook.calendar._requests") as mock_req:
            mock_req.return_value.get.return_value = fake_response
            result = mixin.get_event("evt1")

        self.assertEqual(result, {"id": "evt1", "subject": "Test"})

    def test_get_event_returns_none_on_404(self):
        from unittest.mock import MagicMock, patch

        from core.outlook.calendar import OutlookCalendarMixin

        mixin = OutlookCalendarMixin.__new__(OutlookCalendarMixin)
        fake_response = MagicMock()
        fake_response.status_code = 404

        mixin._headers = MagicMock(return_value={"Authorization": "Bearer tok"})

        with patch("core.outlook.calendar._requests") as mock_req:
            mock_req.return_value.get.return_value = fake_response
            result = mixin.get_event("nonexistent")

        self.assertIsNone(result)

    def test_get_event_raises_on_500(self):
        from unittest.mock import MagicMock, patch

        from core.outlook.calendar import OutlookCalendarMixin

        mixin = OutlookCalendarMixin.__new__(OutlookCalendarMixin)
        fake_response = MagicMock()
        fake_response.status_code = 500
        fake_response.raise_for_status.side_effect = RuntimeError("500 error")

        mixin._headers = MagicMock(return_value={"Authorization": "Bearer tok"})

        with patch("core.outlook.calendar._requests") as mock_req:
            mock_req.return_value.get.return_value = fake_response
            with self.assertRaises(RuntimeError):
                mixin.get_event("bad-id")


class TestCLIExportPlanCommand(unittest.TestCase):
    """Integration-lite test: CLI wiring resolves without import errors."""

    def test_export_plan_command_registered(self):
        """`outlook export-plan` is reachable through the real parser."""
        from calendars.cli.main import app

        parser = app.build_parser()
        args = parser.parse_args(
            ["outlook", "export-plan", "--from", "2026-01-01", "--to", "2026-06-30"]
        )
        self.assertEqual(args.from_date, "2026-01-01")
        self.assertEqual(args.to_date, "2026-06-30")
        self.assertFalse(args.dry_run)

    def test_run_returns_failure_when_service_unavailable(self):
        """A service that cannot be built exits 1 rather than raising."""
        import argparse

        from calendars.outlook import commands

        args = argparse.Namespace(out=None, calendar=None, from_date=None, to_date=None)
        with patch.object(commands, "_build_outlook_service", return_value=None):
            self.assertEqual(commands.run_outlook_export_plan(args), 1)

    def test_default_out_path_resolves_outside_the_checkout(self):
        """The default plan path must not land inside the repo — it holds real calendar data."""
        import argparse

        from calendars.outlook import commands

        captured: dict[str, Any] = {}

        def _capture(request, _proc, _prod):
            captured["out_path"] = request.out_path
            return 0

        args = argparse.Namespace(
            out=None,
            calendar=None,
            from_date=None,
            to_date=None,
            dry_run=True,
            verbose=False,
        )
        with (
            patch.object(commands, "_build_outlook_service", return_value=MagicMock()),
            patch.object(commands, "run_pipeline", side_effect=_capture),
        ):
            commands.run_outlook_export_plan(args)

        out_path = captured["out_path"]
        self.assertEqual(out_path.name, "plan.yaml")
        repo_root = Path(__file__).resolve().parents[2]
        self.assertNotIn(repo_root, out_path.resolve().parents)


if __name__ == "__main__":
    unittest.main()
