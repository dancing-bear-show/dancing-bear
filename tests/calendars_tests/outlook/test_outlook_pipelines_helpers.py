"""Unit tests for refactored outlook_pipelines helper methods."""

from __future__ import annotations

from dataclasses import dataclass
from unittest import TestCase
from unittest import main as unittest_main
from unittest.mock import MagicMock

# --- dedup.py helper tests ---


class TestDedupHelpers(TestCase):
    """Tests for OutlookDedupProcessor helper methods."""

    def _make_processor(self):
        from calendars.outlook_pipelines.dedup import OutlookDedupProcessor

        return OutlookDedupProcessor()

    def test_created_at_returns_earliest(self):
        proc = self._make_processor()
        masters = {
            "S1": [
                {"createdDateTime": "2024-06-01T00:00:00Z"},
                {"createdDateTime": "2024-01-01T00:00:00Z"},
            ]
        }
        self.assertEqual(proc._created_at("S1", masters), "2024-01-01T00:00:00Z")

    def test_created_at_empty_returns_empty(self):
        proc = self._make_processor()
        self.assertEqual(proc._created_at("X", {}), "")

    def test_is_standardized_with_address(self):
        proc = self._make_processor()
        masters = {"S1": [{"location": {"address": {"city": "Toronto"}}}]}
        self.assertTrue(proc._is_standardized("S1", masters))

    def test_is_standardized_with_parens_in_name(self):
        proc = self._make_processor()
        masters = {"S1": [{"location": {"displayName": "Pool (North)"}}]}
        self.assertTrue(proc._is_standardized("S1", masters))

    def test_is_standardized_false_for_plain_name(self):
        proc = self._make_processor()
        masters = {"S1": [{"location": {"displayName": "Pool"}}]}
        self.assertFalse(proc._is_standardized("S1", masters))

    def test_pick_keep_delete_prefers_oldest_by_default(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import DedupSelectionContext
        from calendars.outlook_pipelines.dedup import OutlookDedupRequest

        payload = OutlookDedupRequest(service=MagicMock())
        ctx = DedupSelectionContext(
            sorted_sids=["A", "B"], std=[], non=["A", "B"], newest="B", oldest="A"
        )
        keep, delete = proc._pick_keep_delete(ctx, payload)
        self.assertEqual(keep, "A")
        self.assertEqual(delete, ["B"])

    def test_pick_keep_delete_keep_newest(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import DedupSelectionContext
        from calendars.outlook_pipelines.dedup import OutlookDedupRequest

        payload = OutlookDedupRequest(service=MagicMock(), keep_newest=True)
        ctx = DedupSelectionContext(
            sorted_sids=["A", "B"], std=[], non=["A", "B"], newest="B", oldest="A"
        )
        keep, delete = proc._pick_keep_delete(ctx, payload)
        self.assertEqual(keep, "B")
        self.assertEqual(delete, ["A"])

    def test_pick_keep_delete_prefer_delete_nonstandard(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import DedupSelectionContext
        from calendars.outlook_pipelines.dedup import OutlookDedupRequest

        payload = OutlookDedupRequest(service=MagicMock(), prefer_delete_nonstandard=True)
        ctx = DedupSelectionContext(
            sorted_sids=["A", "B"], std=["A"], non=["B"], newest="B", oldest="A"
        )
        keep, delete = proc._pick_keep_delete(ctx, payload)
        self.assertEqual(keep, "A")
        self.assertEqual(delete, ["B"])

    def test_is_standardized_false_for_empty_address_and_unbalanced_paren(self):
        proc = self._make_processor()
        masters = {
            "S1": [{"location": {"address": {"city": ""}, "displayName": "Pool (North"}}],
            "S2": [{"location": {"address": {"city": "Toronto"}}}],
        }
        self.assertFalse(proc._is_standardized("S1", masters))
        self.assertTrue(proc._is_standardized("S2", masters))
        self.assertFalse(proc._is_standardized("MISSING", masters))

    def test_is_standardized_true_when_any_occurrence_qualifies(self):
        proc = self._make_processor()
        masters = {
            "S1": [
                {"location": {"displayName": "Pool"}},
                {"location": {"displayName": "Pool (North)"}},
            ]
        }
        self.assertTrue(proc._is_standardized("S1", masters))

    def test_pick_keep_delete_delete_standardized_keeps_nonstandard(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import DedupSelectionContext
        from calendars.outlook_pipelines.dedup import OutlookDedupRequest

        ctx = DedupSelectionContext(
            sorted_sids=["A", "B", "C"], std=["A"], non=["B", "C"], newest="C", oldest="A"
        )
        payload = OutlookDedupRequest(service=MagicMock(), delete_standardized=True)
        self.assertEqual(proc._pick_keep_delete(ctx, payload), ("B", ["A"]))
        payload_newest = OutlookDedupRequest(
            service=MagicMock(), delete_standardized=True, keep_newest=True
        )
        self.assertEqual(proc._pick_keep_delete(ctx, payload_newest), ("C", ["A"]))

    def test_pick_keep_delete_flags_fall_through_without_both_groups(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import DedupSelectionContext
        from calendars.outlook_pipelines.dedup import OutlookDedupRequest

        ctx = DedupSelectionContext(
            sorted_sids=["A", "B"], std=[], non=["A", "B"], newest="B", oldest="A"
        )
        payload = OutlookDedupRequest(
            service=MagicMock(), prefer_delete_nonstandard=True, delete_standardized=True
        )
        self.assertEqual(proc._pick_keep_delete(ctx, payload), ("A", ["B"]))

    def test_pick_keep_delete_standardized_only_falls_through_to_base_keep(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import DedupSelectionContext
        from calendars.outlook_pipelines.dedup import OutlookDedupRequest

        ctx = DedupSelectionContext(
            sorted_sids=["A", "B"], std=["A"], non=[], newest="B", oldest="A"
        )
        payload = OutlookDedupRequest(service=MagicMock(), delete_standardized=True)
        self.assertEqual(proc._pick_keep_delete(ctx, payload), ("A", ["B"]))


# --- schedule_import.py helper tests ---


class TestScheduleImportHelpers(TestCase):
    """Tests for OutlookScheduleImportProcessor helper methods."""

    def _make_processor(self, loader=None):
        from calendars.outlook_pipelines.schedule_import import OutlookScheduleImportProcessor

        return OutlookScheduleImportProcessor(schedule_loader=loader)

    def test_ensure_calendar_success(self):
        proc = self._make_processor()
        svc = MagicMock()
        svc.ensure_calendar_exists.return_value = "cal-1"
        cal_id = proc._ensure_calendar(svc, "Family")
        self.assertEqual(cal_id, "cal-1")

    def test_ensure_calendar_failure(self):
        proc = self._make_processor()
        svc = MagicMock()
        svc.ensure_calendar_exists.side_effect = RuntimeError("fail")
        with self.assertRaises(RuntimeError) as ctx:
            proc._ensure_calendar(svc, "Bad")
        self.assertIn("fail", str(ctx.exception))

    def test_load_items_success(self):
        items = [MagicMock(subject="Test")]
        proc = self._make_processor(loader=lambda *_, **__: items)
        from calendars.outlook_pipelines.schedule_import import OutlookScheduleImportRequest

        payload = OutlookScheduleImportRequest(
            source="f.csv",
            kind=None,
            calendar=None,
            tz=None,
            until=None,
            dry_run=False,
            no_reminder=False,
            service=MagicMock(),
        )
        result = proc._load_items(payload)
        self.assertEqual(result, items)

    def test_load_items_value_error(self):
        proc = self._make_processor(
            loader=lambda *_, **__: (_ for _ in ()).throw(ValueError("bad"))
        )
        from calendars.outlook_pipelines.schedule_import import OutlookScheduleImportRequest

        payload = OutlookScheduleImportRequest(
            source="f.csv",
            kind=None,
            calendar=None,
            tz=None,
            until=None,
            dry_run=False,
            no_reminder=False,
            service=MagicMock(),
        )
        with self.assertRaises(ValueError) as ctx:
            proc._load_items(payload)
        self.assertIn("bad", str(ctx.exception))

    def test_create_one_off_dry_run(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import ScheduleImportContext
        from calendars.outlook_pipelines.schedule_import import OutlookScheduleImportRequest

        @dataclass
        class FakeItem:
            subject: str = "Test"
            start_iso: str = "2025-01-01T10:00:00"
            end_iso: str = "2025-01-01T11:00:00"
            notes: str = ""
            location: str = ""

        svc = MagicMock()
        payload = OutlookScheduleImportRequest(
            source="",
            kind=None,
            calendar=None,
            tz=None,
            until=None,
            dry_run=True,
            no_reminder=False,
            service=svc,
        )
        logs = []
        ctx = ScheduleImportContext(svc=svc, cal_id="cal-1", cal_name="Cal", logs=logs)
        result = proc._create_one_off(FakeItem(), ctx, payload)
        self.assertEqual(result, 1)
        self.assertIn("[dry-run]", logs[0])
        svc.create_event.assert_not_called()

    def test_create_one_off_service_error_logged_and_not_counted(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import ScheduleImportContext
        from calendars.outlook_pipelines.schedule_import import OutlookScheduleImportRequest

        @dataclass
        class FakeItem:
            subject: str = "Test"
            start_iso: str = "2025-01-01T10:00:00"
            end_iso: str = "2025-01-01T11:00:00"
            notes: str = ""
            location: str = ""

        payload = OutlookScheduleImportRequest(
            source="",
            kind=None,
            calendar=None,
            tz=None,
            until=None,
            dry_run=False,
            no_reminder=False,
            service=MagicMock(),
        )
        ok_svc = MagicMock()
        ok_logs: list[str] = []
        ok_ctx = ScheduleImportContext(svc=ok_svc, cal_id="cal-1", cal_name="Cal", logs=ok_logs)
        self.assertEqual(proc._create_one_off(FakeItem(), ok_ctx, payload), 1)
        self.assertEqual(ok_logs, ["Created one-off 'Test'"])

        bad_svc = MagicMock()
        bad_svc.create_event.side_effect = RuntimeError("boom")
        bad_logs: list[str] = []
        bad_ctx = ScheduleImportContext(svc=bad_svc, cal_id="cal-1", cal_name="Cal", logs=bad_logs)
        self.assertEqual(proc._create_one_off(FakeItem(), bad_ctx, payload), 0)
        self.assertEqual(bad_logs, ["Failed to create one-off 'Test': boom"])


# --- add.py helper tests ---


class TestAddHelpers(TestCase):
    """Tests for OutlookAddProcessor helper methods."""

    def _make_processor(self):
        from calendars.outlook_pipelines.add import OutlookAddProcessor

        return OutlookAddProcessor()

    def test_resolve_reminder_force_no_reminder(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines.add import OutlookAddRequest

        payload = OutlookAddRequest(
            config_path="", dry_run=False, force_no_reminder=True, service=MagicMock()
        )
        no_rem, rem_min = proc._resolve_reminder({"is_reminder_on": True}, payload)
        self.assertTrue(no_rem)
        self.assertIsNone(rem_min)

    def test_resolve_reminder_yaml_off(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines.add import OutlookAddRequest

        payload = OutlookAddRequest(
            config_path="", dry_run=False, force_no_reminder=False, service=MagicMock()
        )
        no_rem, _rem_min = proc._resolve_reminder({"is_reminder_on": False}, payload)
        self.assertTrue(no_rem)

    def test_resolve_reminder_with_minutes_overrides(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines.add import OutlookAddRequest

        payload = OutlookAddRequest(
            config_path="", dry_run=False, force_no_reminder=True, service=MagicMock()
        )
        no_rem, rem_min = proc._resolve_reminder({"reminder_minutes": 15}, payload)
        self.assertFalse(no_rem)
        self.assertEqual(rem_min, 15)

    def test_create_single_dry_run(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import EventProcessingContext
        from calendars.outlook_pipelines.add import OutlookAddRequest

        svc = MagicMock()
        payload = OutlookAddRequest(
            config_path="", dry_run=True, force_no_reminder=False, service=svc
        )
        logs = []
        nev = {"start": "2025-01-01T10:00:00", "end": "2025-01-01T11:00:00"}
        ctx = EventProcessingContext(
            idx=1, nev=nev, subj="Test", no_rem=False, rem_minutes=None, logs=logs
        )
        result = proc._create_single(ctx, payload)
        self.assertEqual(result, 1)
        self.assertIn("[dry-run]", logs[0])
        svc.create_event.assert_not_called()

    def test_create_single_missing_start_end(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import EventProcessingContext
        from calendars.outlook_pipelines.add import OutlookAddRequest

        payload = OutlookAddRequest(
            config_path="", dry_run=False, force_no_reminder=False, service=MagicMock()
        )
        logs = []
        nev = {}
        ctx = EventProcessingContext(
            idx=1, nev=nev, subj="Test", no_rem=False, rem_minutes=None, logs=logs
        )
        result = proc._create_single(ctx, payload)
        self.assertEqual(result, 0)
        self.assertIn("missing start/end", logs[0])

    def test_create_recurring_dry_run(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import EventProcessingContext
        from calendars.outlook_pipelines.add import OutlookAddRequest

        svc = MagicMock()
        payload = OutlookAddRequest(
            config_path="", dry_run=True, force_no_reminder=False, service=svc
        )
        logs = []
        nev = {"repeat": "weekly", "byday": ["MO"], "start_time": "10:00", "end_time": "11:00"}
        ctx = EventProcessingContext(
            idx=1, nev=nev, subj="Series", no_rem=False, rem_minutes=None, logs=logs
        )
        result = proc._create_recurring(ctx, payload)
        self.assertEqual(result, 1)
        self.assertIn("[dry-run]", logs[0])
        svc.create_recurring_event.assert_not_called()

    def test_create_recurring_skips_missing_end_time_and_logs_service_error(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines._context import EventProcessingContext
        from calendars.outlook_pipelines.add import OutlookAddRequest

        nev = {"repeat": "weekly", "start_time": "10:00", "end_time": "11:00"}

        def run(svc, nev):
            payload = OutlookAddRequest(
                config_path="", dry_run=False, force_no_reminder=False, service=svc
            )
            logs: list[str] = []
            ctx = EventProcessingContext(
                idx=1, nev=nev, subj="Series", no_rem=False, rem_minutes=None, logs=logs
            )
            return proc._create_recurring(ctx, payload), logs

        ok_svc = MagicMock()
        ok_svc.create_recurring_event.return_value = {"id": "E1"}
        result, logs = run(ok_svc, nev)
        self.assertEqual(result, 1)
        self.assertEqual(logs, ["[1] Created series: E1 Series"])

        skip_svc = MagicMock()
        result, logs = run(skip_svc, {"repeat": "weekly", "start_time": "10:00"})
        self.assertEqual(result, 0)
        self.assertIn("must be non-empty strings", logs[0])
        self.assertIn("None", logs[0])
        skip_svc.create_recurring_event.assert_not_called()

        err_svc = MagicMock()
        err_svc.create_recurring_event.side_effect = RuntimeError("boom")
        result, logs = run(err_svc, nev)
        self.assertEqual(result, 0)
        self.assertEqual(logs, ["[1] Failed to create series 'Series': boom"])

    def test_resolve_reminder_defaults_to_reminder_on_without_flags(self):
        proc = self._make_processor()
        from calendars.outlook_pipelines.add import OutlookAddRequest

        payload = OutlookAddRequest(
            config_path="", dry_run=False, force_no_reminder=False, service=MagicMock()
        )
        self.assertEqual(proc._resolve_reminder({}, payload), (False, None))
        self.assertEqual(proc._resolve_reminder({"is_reminder_on": False}, payload), (True, None))
        self.assertEqual(
            proc._resolve_reminder({"is_reminder_on": False, "reminder_minutes": 30}, payload),
            (False, 30),
        )


if __name__ == "__main__":
    unittest_main()
