"""Additional tests for schedule/pipeline.py covering previously uncovered lines: plan keys, have-map and create determination."""

from __future__ import annotations

import unittest

from schedule.pipeline import (
    SyncMatchContext,
    _build_have_map,
    _build_plan_keys,
    _determine_creates,
    _find_missing_series,
    _should_create_oneoff,
)


class TestBuildPlanKeys(unittest.TestCase):
    def test_builds_keys_for_oneoffs(self):
        events = [
            {"subject": "Meeting", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"},
        ]
        plan_st_keys, _series_by_subject, planned_subjects = _build_plan_keys(
            events, "2025-01-15", "2025-01-15"
        )
        self.assertEqual(len(plan_st_keys), 1)
        self.assertEqual(len(planned_subjects), 1)

    def test_builds_keys_for_recurring(self):
        events = [
            {
                "subject": "Standup",
                "repeat": "daily",
                "start_time": "09:00",
                "end_time": "09:30",
                "range": {"start_date": "2025-01-15", "until": "2025-01-17"},
            }
        ]
        plan_st_keys, series_by_subject, _planned_subjects = _build_plan_keys(
            events, "2025-01-15", "2025-01-17"
        )
        self.assertEqual(len(plan_st_keys), 3)
        self.assertIn("standup", series_by_subject)

    def test_skips_events_without_subject(self):
        events = [{"start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        plan_st_keys, _series, planned = _build_plan_keys(events, "2025-01-15", "2025-01-15")
        self.assertEqual(len(plan_st_keys), 0)
        self.assertEqual(len(planned), 0)


class TestBuildHaveMap(unittest.TestCase):
    def test_builds_map_from_occurrences(self):
        occ = [
            {
                "id": "event-1",
                "subject": "Meeting",
                "start": {"dateTime": "2025-01-15T10:00:00"},
                "end": {"dateTime": "2025-01-15T11:00:00"},
            }
        ]
        _have_map, have_keys = _build_have_map(occ)
        self.assertEqual(len(have_keys), 1)
        key = next(iter(have_keys))
        self.assertIn("meeting", key)

    def test_handles_non_dict_start_end(self):
        occ = [
            {
                "id": "event-1",
                "subject": "AllDay",
                "start": "2025-01-15",
                "end": "2025-01-16",
            }
        ]
        _have_map, have_keys = _build_have_map(occ)
        self.assertEqual(len(have_keys), 1)


class TestFindMissingSeries(unittest.TestCase):
    def test_finds_missing_series(self):
        series_by_subject = {
            "standup": {"subject": "Standup"},
            "meeting": {"subject": "Meeting"},
        }
        present_subjects = {"meeting"}
        result = _find_missing_series(series_by_subject, present_subjects)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["subject"], "Standup")

    def test_empty_when_all_present(self):
        series_by_subject = {"standup": {"subject": "Standup"}}
        present_subjects = {"standup"}
        result = _find_missing_series(series_by_subject, present_subjects)
        self.assertEqual(result, [])


class TestShouldCreateOneoff(unittest.TestCase):
    def test_returns_false_when_no_start_end(self):
        e = {"subject": "Event"}
        result = _should_create_oneoff(e, "subject-time", [], set())
        self.assertFalse(result)

    def test_returns_true_for_subject_time_match(self):
        e = {"subject": "Event", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}
        key = "event|2025-01-15T10:00|2025-01-15T11:00"
        result = _should_create_oneoff(e, "subject-time", [key], set())
        self.assertTrue(result)

    def test_returns_false_for_subject_time_no_match(self):
        e = {"subject": "Event", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}
        result = _should_create_oneoff(e, "subject-time", [], set())
        self.assertFalse(result)

    def test_returns_true_for_subject_mode_when_not_present(self):
        e = {"subject": "New Event", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}
        result = _should_create_oneoff(e, "subject", [], {"existing event"})
        self.assertTrue(result)

    def test_returns_false_for_subject_mode_when_present(self):
        e = {"subject": "Existing Event", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}
        result = _should_create_oneoff(e, "subject", [], {"existing event"})
        self.assertFalse(result)


class TestDetermineCreates(unittest.TestCase):
    def test_determines_creates(self):
        events = [{"subject": "New Event", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}]
        series_by_subject = {"missing_series": {"subject": "Missing Series"}}
        ctx = SyncMatchContext(
            plan_st_keys={"new event|2025-01-15T10:00|2025-01-15T11:00"},
            planned_subjects_set={"new event"},
            have_keys=set(),
            have_map={},
            match_mode="subject-time",
        )
        to_create_series, _to_create_oneoffs = _determine_creates(
            events, series_by_subject, set(), ctx
        )
        self.assertEqual(len(to_create_series), 1)

    def test_oneoff_already_in_calendar_is_not_created(self):
        event = {"subject": "Dentist", "start": "2025-01-15T10:00", "end": "2025-01-15T11:00"}
        key = "dentist|2025-01-15T10:00|2025-01-15T11:00"

        def ctx_with(have_keys: set[str]) -> SyncMatchContext:
            return SyncMatchContext(
                plan_st_keys={key},
                planned_subjects_set={"dentist"},
                have_keys=have_keys,
                have_map={},
                match_mode="subject-time",
            )

        _series, missing = _determine_creates([event], {}, set(), ctx_with(set()))
        self.assertEqual(missing, [event])
        _series, present = _determine_creates([event], {}, {"dentist"}, ctx_with({key}))
        self.assertEqual(present, [])


if __name__ == "__main__":
    unittest.main()
