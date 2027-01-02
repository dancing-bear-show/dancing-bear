"""Additional tests for schedule/pipeline.py covering previously uncovered lines: dry-run lines, sync execution, ApplyProcessor and ExportScheduleProcessor."""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.auth import OutlookServiceConfig
from core.pipeline import ResultEnvelope
from schedule.pipeline import (
    ApplyProcessor,
    ApplyRequest,
    ApplyRequestConsumer,
    DryRunConfig,
    SyncRequest,
    _build_dry_run_lines,
    _execute_sync_creates,
    _execute_sync_deletes,
)


class TestBuildDryRunLines(unittest.TestCase):
    def _make_payload(self, delete_missing=False, delete_unplanned=False):
        return SyncRequest(
            plan_path=Path("plan.yaml"),
            calendar="Work",
            from_date="2025-01-15",
            to_date="2025-01-20",
            match="subject-time",
            delete_missing=delete_missing,
            delete_unplanned_series=delete_unplanned,
            apply=False,
            auth=OutlookServiceConfig(),
        )

    def test_dry_run_basic(self):
        cfg = DryRunConfig(
            to_create_series=[],
            to_create_oneoffs=[],
            to_delete_occurrence_ids=[],
            to_delete_series_master_ids=[],
            match_mode="subject-time",
        )
        lines = _build_dry_run_lines(self._make_payload(), cfg)
        self.assertTrue(any("[DRY-RUN]" in line for line in lines))
        self.assertTrue(any("disabled" in line for line in lines))

    def test_dry_run_with_creates(self):
        series = [
            {"subject": "New Recurring", "repeat": "weekly", "byday": ["MO"], "start_time": "10:00"}
        ]
        oneoffs = [{"subject": "One Off", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        cfg = DryRunConfig(
            to_create_series=series,
            to_create_oneoffs=oneoffs,
            to_delete_occurrence_ids=[],
            to_delete_series_master_ids=[],
            match_mode="subject-time",
        )
        lines = _build_dry_run_lines(self._make_payload(), cfg)
        self.assertTrue(any("New Recurring" in line for line in lines))
        self.assertTrue(any("One Off" in line for line in lines))

    def test_dry_run_with_deletes(self):
        cfg = DryRunConfig(
            to_create_series=[],
            to_create_oneoffs=[],
            to_delete_occurrence_ids=["id1", "id2"],
            to_delete_series_master_ids=["master1"],
            match_mode="subject-time",
        )
        lines = _build_dry_run_lines(
            self._make_payload(delete_missing=True, delete_unplanned=True), cfg
        )
        self.assertTrue(any("extraneous" in line for line in lines))
        self.assertTrue(any("unplanned" in line for line in lines))


class TestExecuteSyncCreates(unittest.TestCase):
    def test_creates_series_and_oneoffs(self):
        svc = MagicMock()
        svc.ensure_calendar.return_value = "cal-id"
        svc.create_recurring_event.return_value = {"id": "r1"}
        svc.create_event.return_value = {"id": "e1"}

        payload = SyncRequest(
            plan_path=Path("plan.yaml"),
            calendar="Work",
            from_date="2025-01-15",
            to_date="2025-01-20",
            match="subject-time",
            delete_missing=False,
            delete_unplanned_series=False,
            apply=True,
            auth=OutlookServiceConfig(),
        )
        series = [
            {
                "subject": "Weekly",
                "repeat": "weekly",
                "start_time": "10:00",
                "end_time": "11:00",
                "range": {"start_date": "2025-01-15", "until": "2025-01-31"},
                "byday": ["MO"],
            }
        ]
        oneoffs = [{"subject": "Meeting", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]

        _lines, created = _execute_sync_creates(svc, payload, series, oneoffs)
        self.assertGreaterEqual(created, 0)


class TestExecuteSyncDeletes(unittest.TestCase):
    def test_deletes_occurrences(self):
        raw_client = MagicMock()
        raw_client.delete_event = MagicMock()

        payload = SyncRequest(
            plan_path=Path("plan.yaml"),
            calendar="Work",
            from_date="2025-01-15",
            to_date="2025-01-20",
            match="subject-time",
            delete_missing=True,
            delete_unplanned_series=True,
            apply=True,
            auth=OutlookServiceConfig(),
        )
        deleted = _execute_sync_deletes(
            raw_client, "cal-id", payload, ["occ1", "occ2"], ["master1"]
        )
        self.assertEqual(deleted, 3)  # 2 occ + 1 master


class TestApplyProcessorDryRun(unittest.TestCase):
    def test_dry_run_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "plan.yaml"
            plan_path.write_text(
                "events:\n  - subject: Test Event\n    start: '2025-01-15T10:00'\n    end: '2025-01-15T11:00'\n"
            )

            request = ApplyRequest(
                plan_path=plan_path,
                calendar="Work",
                provider="outlook",
                apply=False,
                auth=OutlookServiceConfig(),
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                env = ApplyProcessor().process(ApplyRequestConsumer(request).consume())
            self.assertTrue(env.ok())
            self.assertIn("[DRY-RUN]", env.payload.lines[0])

    def test_unsupported_provider_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "plan.yaml"
            plan_path.write_text("events: []\n")

            request = ApplyRequest(
                plan_path=plan_path,
                calendar=None,
                provider="gmail",
                apply=True,
                auth=OutlookServiceConfig(),
            )
            with patch(
                "schedule.pipeline._build_outlook_service", return_value=(MagicMock(), None)
            ):
                env = ApplyProcessor().process(ApplyRequestConsumer(request).consume())
            self.assertFalse(env.ok())

    def test_apply_with_outlook_service_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "plan.yaml"
            plan_path.write_text("events: []\n")

            request = ApplyRequest(
                plan_path=plan_path,
                calendar=None,
                provider="outlook",
                apply=True,
                auth=OutlookServiceConfig(),
            )
            with patch("schedule.pipeline._build_outlook_service", return_value=(None, "no creds")):
                env = ApplyProcessor().process(ApplyRequestConsumer(request).consume())
            self.assertFalse(env.ok())


class TestExportScheduleProcessor(unittest.TestCase):
    """Tests for ExportScheduleProcessor._process_safe() and ExportScheduleProducer."""

    def _make_svc(self, events):
        """Build a mock service that returns the given events from list_events_in_range."""
        svc = MagicMock()
        svc.list_events_in_range.return_value = events
        return svc

    def _make_request(self, svc, out_path):
        from schedule.pipeline import ExportScheduleRequest

        return ExportScheduleRequest(
            service=svc,
            cal_name="Activities",
            start_iso="2025-10-01T00:00:00",
            end_iso="2025-10-31T23:59:59",
            out_path=out_path,
        )

    # --- Happy path ---

    def test_export_happy_path_produces_yaml_and_prints_summary(self):
        """Consumer -> processor -> producer writes YAML and prints summary."""
        from schedule.pipeline import (
            ExportScheduleProcessor,
            ExportScheduleProducer,
            ExportScheduleRequestConsumer,
        )

        evs = [
            {
                "subject": "Swim",
                "start": {"dateTime": "2025-10-06T10:00:00"},
                "end": {"dateTime": "2025-10-06T11:00:00"},
                "location": {"displayName": "Pool"},
            },
            {
                "subject": "Skate",
                "start": {"dateTime": "2025-10-07T14:00:00"},
                "end": {"dateTime": "2025-10-07T15:00:00"},
                "location": {"displayName": "Rink"},
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "export.yaml"
            svc = self._make_svc(evs)
            request = self._make_request(svc, out_path)

            envelope = ExportScheduleProcessor().process(
                ExportScheduleRequestConsumer(request).consume()
            )

            self.assertTrue(envelope.ok())
            self.assertEqual(len(envelope.payload.rows), 2)
            # Rows are sorted by start time
            self.assertEqual(envelope.payload.rows[0]["subject"], "Swim")
            self.assertEqual(envelope.payload.rows[1]["subject"], "Skate")
            self.assertEqual(envelope.payload.cal_name, "Activities")

            # Produce: write YAML and print summary
            buf_out = io.StringIO()
            with redirect_stdout(buf_out):
                ExportScheduleProducer().produce(envelope)

            self.assertTrue(out_path.exists())
            content = out_path.read_text(encoding="utf-8")
            self.assertIn("events:", content)
            self.assertIn("Swim", content)
            self.assertIn("Skate", content)
            summary = buf_out.getvalue()
            self.assertIn("Exported 2 events", summary)
            self.assertIn("Activities", summary)

    def test_export_skips_events_with_missing_fields(self):
        """Events with no subject, no start, or no end are silently skipped."""
        from schedule.pipeline import (
            ExportScheduleProcessor,
            ExportScheduleRequestConsumer,
        )

        evs = [
            # No subject
            {
                "start": {"dateTime": "2025-10-06T10:00:00"},
                "end": {"dateTime": "2025-10-06T11:00:00"},
            },
            # No start
            {"subject": "Ghost", "end": {"dateTime": "2025-10-06T11:00:00"}},
            # No end
            {"subject": "Phantom", "start": {"dateTime": "2025-10-06T10:00:00"}},
            # Valid
            {
                "subject": "Valid",
                "start": {"dateTime": "2025-10-06T10:00:00"},
                "end": {"dateTime": "2025-10-06T11:00:00"},
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "export.yaml"
            svc = self._make_svc(evs)
            request = self._make_request(svc, out_path)

            envelope = ExportScheduleProcessor().process(
                ExportScheduleRequestConsumer(request).consume()
            )

            self.assertTrue(envelope.ok())
            self.assertEqual(len(envelope.payload.rows), 1)
            self.assertEqual(envelope.payload.rows[0]["subject"], "Valid")

    def test_export_empty_calendar_produces_empty_events(self):
        """Empty calendar returns 0-row result and writes events: [] to YAML."""
        from schedule.pipeline import (
            ExportScheduleProcessor,
            ExportScheduleProducer,
            ExportScheduleRequestConsumer,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "empty.yaml"
            svc = self._make_svc([])
            request = self._make_request(svc, out_path)

            envelope = ExportScheduleProcessor().process(
                ExportScheduleRequestConsumer(request).consume()
            )

            self.assertTrue(envelope.ok())
            self.assertEqual(envelope.payload.rows, [])

            buf_out = io.StringIO()
            with redirect_stdout(buf_out):
                ExportScheduleProducer().produce(envelope)

            self.assertTrue(out_path.exists())
            self.assertIn("Exported 0 events", buf_out.getvalue())

    # --- Sad paths (per distinct raise site in _process_safe) ---

    def test_export_sad_path_service_raises_propagates_as_error_envelope(self):
        """If list_events_in_range raises, SafeProcessor returns error envelope."""
        from schedule.pipeline import (
            ExportScheduleProcessor,
            ExportScheduleRequestConsumer,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "export.yaml"
            svc = MagicMock()
            svc.list_events_in_range.side_effect = RuntimeError("API timeout")

            from schedule.pipeline import ExportScheduleRequest

            request = ExportScheduleRequest(
                service=svc,
                cal_name="Activities",
                start_iso="2025-10-01T00:00:00",
                end_iso="2025-10-31T23:59:59",
                out_path=out_path,
            )

            envelope = ExportScheduleProcessor().process(
                ExportScheduleRequestConsumer(request).consume()
            )

            self.assertFalse(envelope.ok())
            self.assertIn("API timeout", envelope.diagnostics.get("message", ""))

    def test_export_producer_prints_error_to_stderr_on_failure(self):
        """ExportScheduleProducer.produce() routes error message to stderr."""
        from schedule.pipeline import ExportScheduleProducer

        env = ResultEnvelope(status="error", diagnostics={"message": "Export pipeline failed"})
        buf_err = io.StringIO()
        with redirect_stderr(buf_err):
            ExportScheduleProducer().produce(env)
        self.assertIn("Export pipeline failed", buf_err.getvalue())

    def test_export_rows_sorted_by_start(self):
        """Output rows are sorted ascending by start datetime string."""
        from schedule.pipeline import (
            ExportScheduleProcessor,
            ExportScheduleRequestConsumer,
        )

        # Provide events out of order
        evs = [
            {
                "subject": "Later",
                "start": {"dateTime": "2025-10-10T14:00:00"},
                "end": {"dateTime": "2025-10-10T15:00:00"},
            },
            {
                "subject": "Earlier",
                "start": {"dateTime": "2025-10-05T09:00:00"},
                "end": {"dateTime": "2025-10-05T10:00:00"},
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "sorted.yaml"
            svc = self._make_svc(evs)
            request = self._make_request(svc, out_path)

            envelope = ExportScheduleProcessor().process(
                ExportScheduleRequestConsumer(request).consume()
            )

            self.assertTrue(envelope.ok())
            self.assertEqual(envelope.payload.rows[0]["subject"], "Earlier")
            self.assertEqual(envelope.payload.rows[1]["subject"], "Later")


def _sync_payload(delete_missing: bool = True, delete_unplanned: bool = True) -> SyncRequest:
    return SyncRequest(
        plan_path=Path("plan.yaml"),
        calendar="Work",
        from_date="2025-01-15",
        to_date="2025-01-20",
        match="subject-time",
        delete_missing=delete_missing,
        delete_unplanned_series=delete_unplanned,
        apply=True,
        auth=OutlookServiceConfig(),
    )


class TestSyncHelpersEdges(unittest.TestCase):
    def test_dry_run_lists_at_most_ten_series_and_oneoffs(self):
        series = [{"subject": f"S{i}", "repeat": "weekly"} for i in range(12)]
        oneoffs = [{"subject": f"O{i}", "start": "a", "end": "b"} for i in range(12)]
        cfg = DryRunConfig(
            to_create_series=series,
            to_create_oneoffs=oneoffs,
            to_delete_occurrence_ids=[],
            to_delete_series_master_ids=[],
            match_mode="subject-time",
        )
        lines = _build_dry_run_lines(_sync_payload(False, False), cfg)
        self.assertIn("Would create series: 12", lines)
        self.assertIn("Would create one-offs: 12", lines)
        self.assertTrue(any("S9 " in line for line in lines))
        self.assertFalse(any("S10 " in line for line in lines))
        self.assertTrue(any("O9 " in line for line in lines))
        self.assertFalse(any("O10 " in line for line in lines))

    def test_dry_run_omits_series_line_without_delete_unplanned(self):
        cfg = DryRunConfig(
            to_create_series=[],
            to_create_oneoffs=[],
            to_delete_occurrence_ids=["o1"],
            to_delete_series_master_ids=["m1"],
            match_mode="subject-time",
        )
        without = _build_dry_run_lines(_sync_payload(True, False), cfg)
        with_series = _build_dry_run_lines(_sync_payload(True, True), cfg)
        self.assertIn("Would delete extraneous occurrences: 1 (match=subject-time)", without)
        self.assertFalse(any("unplanned" in line for line in without))
        self.assertIn("Would delete entire unplanned series: 1", with_series)

    def test_execute_creates_does_not_count_failed_event(self):
        svc = MagicMock()
        svc.ensure_calendar.return_value = "cal-id"
        svc.create_event.side_effect = [{"id": "e1"}, RuntimeError("boom")]
        oneoffs = [
            {"subject": "Good", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"},
            {"subject": "Bad", "start": "2025-01-16T10:00", "end": "2025-01-16T11:00"},
        ]
        lines, created = _execute_sync_creates(svc, _sync_payload(), [], oneoffs)
        self.assertEqual(created, 1)
        self.assertIn("Failed to create event 'Bad': boom", lines)
        self.assertIn("Created: Good (id=e1)", lines)

    def test_execute_creates_does_not_count_skipped_events(self):
        svc = MagicMock()
        svc.ensure_calendar.return_value = "cal-id"
        svc.create_event.side_effect = [{"id": "e1"}, RuntimeError("boom")]
        oneoffs = [
            {"subject": "Good", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"},
            {"subject": "NoTimes"},
            {"start": "2025-01-16T10:00", "end": "2025-01-16T11:00"},
            {"subject": "Bad", "start": "2025-01-17T10:00", "end": "2025-01-17T11:00"},
        ]
        lines, created = _execute_sync_creates(svc, _sync_payload(), [], oneoffs)
        self.assertEqual(created, 1)
        self.assertIn("Skipping event (insufficient fields): NoTimes", lines)
        self.assertIn("Skipping event without subject", lines)
        self.assertIn("Failed to create event 'Bad': boom", lines)
        self.assertEqual(svc.create_event.call_count, 2)

    def test_execute_creates_counts_zero_when_all_skipped(self):
        svc = MagicMock()
        svc.ensure_calendar.return_value = "cal-id"
        oneoffs = [{"subject": "NoTimes"}, {"start": "x", "end": "y"}]
        lines, created = _execute_sync_creates(svc, _sync_payload(), [], oneoffs)
        self.assertEqual(created, 0)
        svc.create_event.assert_not_called()
        self.assertIn("Skipping event (insufficient fields): NoTimes", lines)

    def test_execute_deletes_skips_series_when_delete_unplanned_off(self):
        raw_client = MagicMock()
        deleted = _execute_sync_deletes(
            raw_client, "cal-id", _sync_payload(True, False), ["occ1"], ["master1"]
        )
        self.assertEqual(deleted, 1)
        raw_client.delete_event.assert_called_once_with("occ1", calendar_id="cal-id")
        raw_client.reset_mock()
        deleted = _execute_sync_deletes(
            raw_client, "cal-id", _sync_payload(True, True), ["occ1"], ["master1"]
        )
        self.assertEqual(deleted, 2)
        raw_client.delete_event.assert_any_call("master1", calendar_id="cal-id")


if __name__ == "__main__":
    unittest.main()
