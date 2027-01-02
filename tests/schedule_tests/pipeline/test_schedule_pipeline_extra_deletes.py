"""Additional tests for schedule/pipeline.py covering previously uncovered lines: series maps and delete determination."""

from __future__ import annotations

import unittest
from pathlib import Path

from core.auth import OutlookServiceConfig
from schedule.pipeline import (
    SyncMatchContext,
    SyncRequest,
    _build_series_maps,
    _determine_deletes,
    _find_occurrences_to_delete_by_subject,
    _find_occurrences_to_delete_by_time,
    _find_series_to_delete,
    _should_delete_series,
)


class TestFindOccurrencesToDeleteByTime(unittest.TestCase):
    def test_finds_single_instance_events(self):
        have_map = {
            "event|2025-01-15T10:00|2025-01-15T11:00": {
                "id": "event-id-1",
                "type": "singleInstance",
            }
        }
        extra_keys = ["event|2025-01-15T10:00|2025-01-15T11:00"]
        result = _find_occurrences_to_delete_by_time(extra_keys, have_map)
        self.assertIn("event-id-1", result)

    def test_finds_occurrence_type_events(self):
        have_map = {
            "event|2025-01-15T10:00|2025-01-15T11:00": {
                "id": "occ-id",
                "type": "occurrence",
                "seriesMasterId": "master-id",
            }
        }
        extra_keys = ["event|2025-01-15T10:00|2025-01-15T11:00"]
        result = _find_occurrences_to_delete_by_time(extra_keys, have_map)
        self.assertIn("occ-id", result)

    def test_skips_events_without_id(self):
        have_map = {"event|2025-01-15T10:00|2025-01-15T11:00": {"type": "singleInstance"}}
        extra_keys = ["event|2025-01-15T10:00|2025-01-15T11:00"]
        result = _find_occurrences_to_delete_by_time(extra_keys, have_map)
        self.assertEqual(result, [])


class TestFindOccurrencesToDeleteBySubject(unittest.TestCase):
    def test_deletes_unplanned_subjects(self):
        have_map = {
            "unplanned|t1|t2": {"id": "del-id", "subject": "Unplanned Event"},
            "planned|t3|t4": {"id": "keep-id", "subject": "Planned Event"},
        }
        planned_subjects = {"planned event"}
        result = _find_occurrences_to_delete_by_subject(have_map, planned_subjects)
        self.assertIn("del-id", result)
        self.assertNotIn("keep-id", result)

    def test_skips_planned_subjects_and_events_without_id(self):
        have_map = {
            "planned|t1|t2": {"id": "keep-id", "subject": "  Planned  "},
            "noid|t3|t4": {"subject": "Unplanned"},
            "blank|t5|t6": {"id": "blank-id", "subject": None},
            "other|t7|t8": {"id": "del-id", "subject": "Other"},
        }
        result = _find_occurrences_to_delete_by_subject(have_map, {"planned"})
        self.assertEqual(result, ["blank-id", "del-id"])


class TestBuildSeriesMaps(unittest.TestCase):
    def test_builds_maps(self):
        have_map = {
            "event1|t1|t2": {
                "id": "occ1",
                "subject": "Recurring",
                "seriesMasterId": "master1",
            },
            "event2|t3|t4": {
                "id": "occ2",
                "subject": "Recurring",
                "seriesMasterId": "master1",
            },
        }
        series_keys, series_subject = _build_series_maps(have_map)
        self.assertIn("master1", series_keys)
        self.assertEqual(len(series_keys["master1"]), 2)
        self.assertEqual(series_subject["master1"], "Recurring")

    def test_skips_occurrences_without_series_master_and_blank_subjects(self):
        have_map = {
            "single|t1|t2": {"id": "s1", "subject": "Single"},
            "a|t3|t4": {"id": "o1", "subject": "  ", "seriesMasterId": "m1"},
            "b|t5|t6": {"id": "o2", "subject": " First ", "seriesMasterId": "m1"},
            "c|t7|t8": {"id": "o3", "subject": "Second", "seriesMasterId": "m1"},
        }
        series_keys, series_subject = _build_series_maps(have_map)
        self.assertEqual(series_keys, {"m1": ["a|t3|t4", "b|t5|t6", "c|t7|t8"]})
        self.assertEqual(series_subject, {"m1": "First"})


class TestShouldDeleteSeries(unittest.TestCase):
    def test_does_not_delete_planned_series(self):
        ctx = SyncMatchContext(
            plan_st_keys=set(),
            planned_subjects_set={"recurring meeting"},
            have_keys=set(),
            have_map={},
            match_mode="subject-time",
        )
        series_subject = {"master1": "Recurring Meeting"}
        result = _should_delete_series("master1", [], series_subject, ctx)
        self.assertFalse(result)

    def test_deletes_unplanned_series_in_subject_time_mode(self):
        ctx = SyncMatchContext(
            plan_st_keys={"planned|t1|t2"},
            planned_subjects_set={"planned"},
            have_keys=set(),
            have_map={},
            match_mode="subject-time",
        )
        series_subject = {"master1": "Unplanned"}
        result = _should_delete_series("master1", ["unplanned|t3|t4"], series_subject, ctx)
        self.assertTrue(result)

    def test_keeps_series_with_a_planned_time_key_in_subject_time_mode(self):
        ctx = SyncMatchContext(
            plan_st_keys={"unplanned|t3|t4"},
            planned_subjects_set={"planned"},
            have_keys=set(),
            have_map={},
            match_mode="subject-time",
        )
        series_subject = {"master1": "Unplanned"}
        result = _should_delete_series(
            "master1", ["unplanned|t1|t2", "unplanned|t3|t4"], series_subject, ctx
        )
        self.assertFalse(result)

    def test_deletes_unplanned_series_in_subject_mode_even_with_matching_time_key(self):
        ctx = SyncMatchContext(
            plan_st_keys={"unplanned|t1|t2"},
            planned_subjects_set={"planned"},
            have_keys=set(),
            have_map={},
            match_mode="subject",
        )
        series_subject = {"master1": "Unplanned"}
        result = _should_delete_series("master1", ["unplanned|t1|t2"], series_subject, ctx)
        self.assertTrue(result)

    def test_series_without_known_subject_is_not_treated_as_planned(self):
        ctx = SyncMatchContext(
            plan_st_keys=set(),
            planned_subjects_set={"planned"},
            have_keys=set(),
            have_map={},
            match_mode="subject",
        )
        self.assertTrue(_should_delete_series("missing", ["x|t1|t2"], {}, ctx))


class TestFindSeriesToDelete(unittest.TestCase):
    def test_finds_unplanned_series(self):
        have_map = {
            "unplanned|t1|t2": {
                "subject": "Unplanned",
                "seriesMasterId": "master-unplanned",
            }
        }
        ctx = SyncMatchContext(
            plan_st_keys={"planned|t3|t4"},
            planned_subjects_set={"planned"},
            have_keys={"unplanned|t1|t2"},
            have_map=have_map,
            match_mode="subject-time",
        )
        result = _find_series_to_delete(ctx)
        self.assertIn("master-unplanned", result)

    def test_keeps_planned_series_and_ignores_non_series_events(self):
        have_map = {
            "planned|t1|t2": {"subject": "Planned", "seriesMasterId": "master-planned"},
            "unplanned|t3|t4": {"subject": "Unplanned", "seriesMasterId": "master-unplanned"},
            "single|t5|t6": {"subject": "Single"},
        }
        ctx = SyncMatchContext(
            plan_st_keys=set(),
            planned_subjects_set={"planned"},
            have_keys=set(have_map),
            have_map=have_map,
            match_mode="subject",
        )
        self.assertEqual(_find_series_to_delete(ctx), ["master-unplanned"])


class TestDetermineDeletes(unittest.TestCase):
    def _make_payload(self, delete_missing=True, delete_unplanned=False):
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

    def test_returns_empty_when_delete_missing_false(self):
        payload = self._make_payload(delete_missing=False)
        ctx = SyncMatchContext(
            plan_st_keys=set(),
            planned_subjects_set=set(),
            have_keys={"extra|t1|t2"},
            have_map={},
            match_mode="subject-time",
        )
        occ_ids, series_ids = _determine_deletes(payload, ctx)
        self.assertEqual(occ_ids, [])
        self.assertEqual(series_ids, [])

    def test_deletes_in_subject_mode(self):
        payload = self._make_payload(delete_missing=True)
        payload.match = "subject"
        have_map = {
            "unplanned|t1|t2": {"id": "del-id", "subject": "Unplanned"},
        }
        ctx = SyncMatchContext(
            plan_st_keys=set(),
            planned_subjects_set={"planned"},
            have_keys={"unplanned|t1|t2"},
            have_map=have_map,
            match_mode="subject",
        )
        occ_ids, _series_ids = _determine_deletes(payload, ctx)
        self.assertIn("del-id", occ_ids)


if __name__ == "__main__":
    unittest.main()
