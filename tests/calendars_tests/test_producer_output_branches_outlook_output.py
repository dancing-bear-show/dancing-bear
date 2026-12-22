"""Tests for uncovered producer output branches in the calendars domain: Gmail and Outlook producers.

Targets:
- calendars/gmail_pipelines.py 514-531 (GmailSweepTopProducer out_path branch)
- calendars/gmail_service.py 97-100 (build_activerh_query programs default)
- calendars/outlook_pipelines/add.py 145-147 (OutlookAddProducer produce)
- calendars/outlook_pipelines/dedup.py 209-210 (OutlookDedupProducer deleted count print)
- calendars/outlook_pipelines/remove.py 218-227 (OutlookRemoveProducer apply=True branch)
- calendars/outlook_pipelines/reminders.py 163 (OutlookRemindersProducer apply non-set_off branch)
- calendars/outlook_pipelines/settings.py 232 (OutlookSettingsProducer apply branch)
- calendars/outlook_pipelines/share.py 64 (OutlookCalendarShareProducer output)
- calendars/outlook_pipelines/verify.py 93-94 (OutlookVerifyProducer no_match branch)
- calendars/outlook_pipelines/schedule_import.py 146-148 (OutlookScheduleImportProducer apply branch)
- calendars/outlook_pipelines/add_event.py 82 (OutlookAddRecurringProducer output)
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from core.pipeline import ResultEnvelope


class TestGmailSweepTopProducerOutPath(unittest.TestCase):
    """Tests for GmailSweepTopProducer._produce_success with out_path set."""

    def test_produce_no_senders_prints_no_stats(self):
        from calendars.gmail_pipeline_sweep_top import GmailSweepTopProducer, GmailSweepTopResult

        payload = GmailSweepTopResult(top_senders=[], freq_days=30, inbox_only=True, out_path=None)
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailSweepTopProducer().produce(env)
        self.assertIn("No sender stats available", buf.getvalue())

    def test_produce_with_out_path_writes_filters_yaml(self):
        from calendars.gmail_pipeline_sweep_top import GmailSweepTopProducer, GmailSweepTopResult

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "filters.yaml"
            payload = GmailSweepTopResult(
                top_senders=[("spam@example.com", 42), ("noise@foo.com", 10)],
                freq_days=14,
                inbox_only=False,
                out_path=out_path,
            )
            env = ResultEnvelope(status="success", payload=payload)
            buf = io.StringIO()
            with redirect_stdout(buf):
                GmailSweepTopProducer().produce(env)
            output = buf.getvalue()
            self.assertIn("spam@example.com", output)
            self.assertIn("noise@foo.com", output)
            self.assertIn(str(out_path), output)
            # File should have been written with filter content
            self.assertTrue(out_path.exists())
            content = out_path.read_text()
            self.assertIn("spam@example.com", content)

    def test_produce_with_senders_no_out_path(self):
        from calendars.gmail_pipeline_sweep_top import GmailSweepTopProducer, GmailSweepTopResult

        payload = GmailSweepTopResult(
            top_senders=[("sender@example.com", 5)],
            freq_days=7,
            inbox_only=True,
            out_path=None,
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailSweepTopProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("sender@example.com", output)
        self.assertIn("7d", output)
        # No "Wrote" line since out_path is None
        self.assertNotIn("Wrote", output)


class TestGmailServiceBuildActiveRHQueryDefault(unittest.TestCase):
    """Tests for GmailService.build_activerh_query with programs default."""

    def test_build_activerh_query_uses_default_programs(self):
        from calendars.gmail_service import GmailService

        result = GmailService.build_activerh_query(days=30)
        # Without explicit programs, defaults include Swimmer, Chess, etc.
        # Result must be a non-empty string
        self.assertIsInstance(result, str)
        self.assertGreater(len(result), 0)

    def test_build_activerh_query_with_explicit_programs(self):
        from calendars.gmail_service import GmailService

        result = GmailService.build_activerh_query(days=7, programs=["Tennis"])
        self.assertIn("Tennis", result)

    def test_build_activerh_query_programs_none_uses_default(self):
        from calendars.gmail_service import GmailService

        # programs=None should trigger the default list
        result_none = GmailService.build_activerh_query(days=30, programs=None)
        result_default = GmailService.build_activerh_query(days=30)
        self.assertEqual(result_none, result_default)


class TestOutlookAddProducerOutput(unittest.TestCase):
    """Tests for OutlookAddProducer._produce_success."""

    def test_produce_dry_run(self):
        from calendars.outlook_pipelines.add import OutlookAddProducer, OutlookAddResult

        payload = OutlookAddResult(
            logs=["[1] Dry-run: would create event"], created=2, dry_run=True
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookAddProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("dry-run", output)
        self.assertIn("2", output)

    def test_produce_apply(self):
        from calendars.outlook_pipelines.add import OutlookAddProducer, OutlookAddResult

        payload = OutlookAddResult(
            logs=["[1] Created event: abc123 Meeting"], created=1, dry_run=False
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookAddProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("1", output)
        # No dry-run suffix
        self.assertNotIn("dry-run", output)


class TestOutlookDedupProducerDeletedCount(unittest.TestCase):
    """Tests for OutlookDedupProducer._produce_success with apply=True."""

    def _make_dup(self):
        from calendars.outlook_pipelines.dedup import OutlookDedupDuplicate

        return OutlookDedupDuplicate(
            subject="Swim Class",
            weekday="mo",
            start_time="09:00",
            end_time="10:00",
            keep="id1",
            delete=["id2"],
        )

    def test_produce_apply_true_shows_deleted_count(self):
        from calendars.outlook_pipelines.dedup import OutlookDedupProducer, OutlookDedupResult

        payload = OutlookDedupResult(
            duplicates=[self._make_dup()],
            apply=True,
            deleted=1,
            logs=["Deleted series master id2"],
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookDedupProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Deleted 1", output)
        self.assertIn("Deleted series master id2", output)

    def test_produce_apply_false_shows_plan_only(self):
        from calendars.outlook_pipelines.dedup import OutlookDedupProducer, OutlookDedupResult

        payload = OutlookDedupResult(
            duplicates=[self._make_dup()],
            apply=False,
            deleted=0,
            logs=[],
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookDedupProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Dry plan only", output)
        self.assertNotIn("Deleted", output)

    def test_produce_no_duplicates(self):
        from calendars.outlook_pipelines.dedup import OutlookDedupProducer, OutlookDedupResult

        payload = OutlookDedupResult(
            duplicates=[],
            apply=False,
            deleted=0,
            logs=[],
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookDedupProducer().produce(env)
        self.assertIn("No duplicate", buf.getvalue())


class TestOutlookRemoveProducerApplyBranch(unittest.TestCase):
    """Tests for OutlookRemoveProducer._produce_success with apply=True."""

    def test_produce_apply_true_shows_deleted(self):
        from calendars.outlook_pipelines.remove import (
            OutlookRemovePlanEntry,
            OutlookRemoveProducer,
            OutlookRemoveResult,
        )

        plan = [OutlookRemovePlanEntry(subject="Swim", series_ids=["s1"], event_ids=[])]
        payload = OutlookRemoveResult(
            plan=plan,
            apply=True,
            deleted=1,
            logs=["Deleted series master: s1 (Swim)"],
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemoveProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Deleted 1", output)
        self.assertIn("Deleted series master", output)

    def test_produce_apply_false_shows_plan(self):
        from calendars.outlook_pipelines.remove import (
            OutlookRemovePlanEntry,
            OutlookRemoveProducer,
            OutlookRemoveResult,
        )

        plan = [OutlookRemovePlanEntry(subject="Swim", series_ids=["s1"], event_ids=["e1"])]
        payload = OutlookRemoveResult(plan=plan, apply=False, deleted=0, logs=[])
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemoveProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Planned deletions", output)
        self.assertIn("Re-run with --apply", output)


class TestOutlookRemindersProducerApplyBranch(unittest.TestCase):
    """Tests for OutlookRemindersProducer._produce_success non-set_off apply branch."""

    def test_produce_apply_set_off(self):
        from calendars.outlook_pipelines.reminders import (
            OutlookRemindersProducer,
            OutlookRemindersResult,
        )

        payload = OutlookRemindersResult(logs=[], updated=3, dry_run=False, set_off=True)
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemindersProducer().produce(env)
        self.assertIn("Disabled reminders on 3", buf.getvalue())

    def test_produce_apply_set_minutes(self):
        from calendars.outlook_pipelines.reminders import (
            OutlookRemindersProducer,
            OutlookRemindersResult,
        )

        payload = OutlookRemindersResult(logs=[], updated=5, dry_run=False, set_off=False)
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemindersProducer().produce(env)
        self.assertIn("Updated reminders on 5", buf.getvalue())

    def test_produce_dry_run(self):
        from calendars.outlook_pipelines.reminders import (
            OutlookRemindersProducer,
            OutlookRemindersResult,
        )

        payload = OutlookRemindersResult(
            logs=["Would update reminder"], updated=2, dry_run=True, set_off=False
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemindersProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Would update reminder", output)
        self.assertIn("Preview complete", output)


class TestOutlookSettingsProducerApplyBranch(unittest.TestCase):
    """Tests for OutlookSettingsProducer._produce_success apply branch."""

    def test_produce_apply(self):
        from calendars.outlook_pipelines.settings import (
            OutlookSettingsProducer,
            OutlookSettingsResult,
        )

        payload = OutlookSettingsResult(logs=[], selected=10, changed=7, dry_run=False)
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookSettingsProducer().produce(env)
        self.assertIn("Applied settings to 7", buf.getvalue())

    def test_produce_dry_run(self):
        from calendars.outlook_pipelines.settings import (
            OutlookSettingsProducer,
            OutlookSettingsResult,
        )

        payload = OutlookSettingsResult(logs=[], selected=5, changed=0, dry_run=True)
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookSettingsProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("5", output)
        self.assertIn("Preview complete", output)


class TestOutlookCalendarShareProducerOutput(unittest.TestCase):
    """Tests for OutlookCalendarShareProducer._produce_success."""

    def test_produce_outputs_share_details(self):
        from calendars.outlook_pipelines.share import (
            OutlookCalendarShareProducer,
            OutlookCalendarShareResult,
        )

        payload = OutlookCalendarShareResult(
            calendar="Work",
            recipient="alice@example.com",
            role="write",
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookCalendarShareProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Work", output)
        self.assertIn("alice@example.com", output)
        self.assertIn("write", output)


class TestOutlookVerifyProducerNoMatch(unittest.TestCase):
    """Tests for OutlookVerifyProducer._produce_success."""

    def test_produce_outputs_counts(self):
        from calendars.outlook_pipelines.verify import OutlookVerifyProducer, OutlookVerifyResult

        payload = OutlookVerifyResult(
            logs=["[1] missing: Swim MO 09:00-10:00 in 'Primary'"],
            total=3,
            duplicates=1,
            missing=1,
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookVerifyProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Checked 3", output)
        self.assertIn("Duplicates: 1", output)
        self.assertIn("Missing: 1", output)
        self.assertIn("missing: Swim", output)

    def test_produce_all_zeros(self):
        from calendars.outlook_pipelines.verify import OutlookVerifyProducer, OutlookVerifyResult

        payload = OutlookVerifyResult(logs=[], total=0, duplicates=0, missing=0)
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookVerifyProducer().produce(env)
        self.assertIn("Checked 0", buf.getvalue())


class TestOutlookScheduleImportProducerApplyBranch(unittest.TestCase):
    """Tests for OutlookScheduleImportProducer._produce_success apply branch."""

    def test_produce_apply(self):
        from calendars.outlook_pipelines.schedule_import import (
            OutlookScheduleImportProducer,
            OutlookScheduleImportResult,
        )

        payload = OutlookScheduleImportResult(
            logs=["Created recurring 'Swim Class'"],
            created=3,
            dry_run=False,
            calendar="Kids",
        )
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookScheduleImportProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("Created 3", output)
        self.assertIn("Kids", output)
        self.assertIn("Created recurring", output)

    def test_produce_dry_run(self):
        from calendars.outlook_pipelines.schedule_import import (
            OutlookScheduleImportProducer,
            OutlookScheduleImportResult,
        )

        payload = OutlookScheduleImportResult(logs=[], created=0, dry_run=True, calendar="Primary")
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookScheduleImportProducer().produce(env)
        self.assertIn("Preview complete", buf.getvalue())


class TestOutlookAddRecurringProducerOutput(unittest.TestCase):
    """Tests for OutlookAddRecurringProducer._produce_success."""

    def test_produce_outputs_event_details(self):
        from calendars.outlook_pipelines.add_event import (
            OutlookAddRecurringProducer,
            OutlookAddRecurringResult,
        )

        payload = OutlookAddRecurringResult(event_id="rec123", subject="Weekly Swim")
        env = ResultEnvelope(status="success", payload=payload)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookAddRecurringProducer().produce(env)
        output = buf.getvalue()
        self.assertIn("rec123", output)
        self.assertIn("Weekly Swim", output)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
