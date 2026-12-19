"""Internal queue_ops/queue_metrics helpers: timestamps, mtimes, wait metrics, insights, job paths.

Tests for worker/queue_ops.py and worker/queue_metrics.py — covering gaps to reach 80%+ line coverage.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from tests.worker_tests.helpers import QueueRootIsolationMixin

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


class TestParseTimestampSafe(unittest.TestCase):
    def test_valid_timestamp(self):
        from worker.queue_ops import _parse_timestamp_safe

        dummy_path = Path("/tmp/x.json")  # nosec B108 - test only
        result = _parse_timestamp_safe("2025-01-01T00:00:00Z", dummy_path, "updated_at")
        self.assertIsNotNone(result)
        self.assertEqual(result.year, 2025)

    def test_empty_string_returns_none(self):
        from worker.queue_ops import _parse_timestamp_safe

        dummy_path = Path("/tmp/x.json")  # nosec B108 - test only
        result = _parse_timestamp_safe("", dummy_path, "updated_at")
        self.assertIsNone(result)

    def test_invalid_timestamp_returns_none(self):
        from worker.queue_ops import _parse_timestamp_safe

        dummy_path = Path("/tmp/x.json")  # nosec B108 - test only
        result = _parse_timestamp_safe("not-a-date", dummy_path, "updated_at")
        self.assertIsNone(result)


class TestGetFileMtime(unittest.TestCase):
    def test_existing_file_returns_datetime(self):
        from worker.queue_ops import _get_file_mtime

        with tempfile.NamedTemporaryFile() as f:
            result = _get_file_mtime(Path(f.name))
        self.assertIsNotNone(result)
        self.assertIsInstance(result, datetime)

    def test_missing_file_returns_none(self):
        from worker.queue_ops import _get_file_mtime

        result = _get_file_mtime(Path("/tmp/no-such-file-xyz.json"))  # nosec B108 - test only
        self.assertIsNone(result)


class TestUpdateWaitMetrics(unittest.TestCase):
    def test_eligible_job_increases_oldest_wait(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        nb = now - timedelta(seconds=100)
        oldest_wait, _ = _update_wait_metrics(nb, None, now, 0, None)
        self.assertGreaterEqual(oldest_wait, 99)

    def test_future_job_sets_next_in(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        nb = now + timedelta(seconds=120)
        _, next_in = _update_wait_metrics(nb, None, now, 0, None)
        self.assertIsNotNone(next_in)
        self.assertGreater(next_in, 0)

    def test_next_in_takes_minimum_of_existing(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        nb = now + timedelta(seconds=60)
        # Existing next_in=300 (larger); new delta ~60 should win (be smaller)
        _, next_in = _update_wait_metrics(nb, None, now, 0, 300)
        self.assertLessEqual(next_in, 300)

    def test_next_in_not_overridden_when_larger(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        nb = now + timedelta(seconds=600)
        # Existing next_in=30 is smaller; must not be replaced by 600
        _, next_in = _update_wait_metrics(nb, None, now, 0, 30)
        self.assertEqual(next_in, 30)

    def test_uses_enq_when_nb_is_none(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        enq = now - timedelta(seconds=50)
        oldest_wait, _ = _update_wait_metrics(None, enq, now, 0, None)
        self.assertGreaterEqual(oldest_wait, 49)


class TestApplyMaxAttempts(unittest.TestCase):
    def test_sets_max_attempts_on_data(self):
        from worker.queue_maintenance import _apply_max_attempts

        data = {}
        _apply_max_attempts(data, 7)
        self.assertEqual(data["max_attempts"], 7)

    def test_invalid_value_does_not_raise(self):
        from worker.queue_maintenance import _apply_max_attempts

        data = {}
        # Should not raise — logs debug instead
        _apply_max_attempts(data, cast(Any, "not-a-number"))  # cast: exercises int() coercion guard


class TestStripErrorField(unittest.TestCase):
    def test_moves_error_to_last_error(self):
        from worker.queue_maintenance import _strip_error_field

        data = {"error": "boom"}
        _strip_error_field(data, Path("/tmp/x.json"))  # nosec B108 - test only
        self.assertNotIn("error", data)
        self.assertEqual(data["last_error"], "boom")

    def test_last_error_set_when_no_error_key(self):
        from worker.queue_maintenance import _strip_error_field

        data = {}
        _strip_error_field(data, Path("/tmp/x.json"))  # nosec B108 - test only
        self.assertIn("last_error", data)


class TestRemoveJobFile(unittest.TestCase):
    def test_removes_existing_file(self):
        from worker.queue_maintenance import _remove_job_file

        with tempfile.NamedTemporaryFile(delete=False, suffix=".json") as f:
            tmp = Path(f.name)
        _remove_job_file(tmp)
        self.assertFalse(tmp.exists())

    def test_missing_file_does_not_raise(self):
        from worker.queue_maintenance import _remove_job_file

        _remove_job_file(Path("/tmp/no-such-file-remove.json"))  # nosec B108 - test only


class TestComputePendingInsights(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_empty_folder_returns_zeros(self):
        from worker.queue_metrics import _compute_pending_insights
        from worker.queue_ops import _ensure_dirs

        paths = _ensure_dirs(self.root)
        now = datetime.now(UTC)
        oldest, next_in, by_pri = _compute_pending_insights(paths["pending"], now)
        self.assertEqual(oldest, 0)
        self.assertIsNone(next_in)
        self.assertEqual(by_pri, {})

    def test_counts_by_priority(self):
        from worker.queue_metrics import _compute_pending_insights
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        enqueue(Job(id="ci1", type="noop", payload={}, priority=2), root=self.root)
        enqueue(Job(id="ci2", type="noop", payload={}, priority=2), root=self.root)
        paths = _ensure_dirs(self.root)
        now = datetime.now(UTC)
        _, _, by_pri = _compute_pending_insights(paths["pending"], now)
        self.assertEqual(by_pri.get("2"), 2)


class TestComputeProcessingOldestAge(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_no_processing_returns_zero(self):
        from worker.queue_metrics import _compute_processing_oldest_age

        now = datetime.now(UTC)
        result = _compute_processing_oldest_age([], now)
        self.assertEqual(result, 0)

    def test_with_processing_job_returns_age(self):
        from worker.queue_metrics import _compute_processing_oldest_age
        from worker.queue_ops import Job, enqueue, list_processing
        from worker.queue_transitions import start_processing

        job = Job(id="age1", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc_path, _tok = claim
        data = json.loads(proc_path.read_text())
        old_ts = (datetime.now(UTC) - timedelta(seconds=50)).strftime("%Y-%m-%dT%H:%M:%SZ")
        data["processing_started_at"] = old_ts
        proc_path.write_text(json.dumps(data), encoding="utf-8")
        items = list_processing(self.root)
        now = datetime.now(UTC)
        result = _compute_processing_oldest_age(items, now)
        self.assertGreaterEqual(result, 49)


class TestListJobPaths(unittest.TestCase):
    def test_nonexistent_folder_returns_empty(self):
        from worker.queue_ops import _list_job_paths

        result = _list_job_paths(Path("/tmp/no-such-folder-xyz"))  # nosec B108 - test only
        self.assertEqual(result, [])

    def test_only_json_files_returned(self):
        from worker.queue_ops import _list_job_paths

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder / "job.json").write_text("{}")
            (folder / "notes.txt").write_text("ignore me")
            result = _list_job_paths(folder)
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].name, "job.json")


class TestReapResolveFallbackToUpdatedAt(unittest.TestCase, QueueRootIsolationMixin):
    """_reap_resolve_start_time falls back to updated_at then mtime."""

    def setUp(self):
        self.setup_queue_root()

    def test_falls_back_to_updated_at_when_no_processing_started_at(self):
        from worker.queue_maintenance import reap_stale_processing_jobs
        from worker.queue_ops import _ensure_dirs

        _ensure_dirs(self.root)
        old_ts = (datetime.now(UTC) - timedelta(seconds=200)).strftime("%Y-%m-%dT%H:%M:%SZ")
        p = self.root / "processing" / "fallback_job.json"
        # Use updated_at but no processing_started_at
        data = {"id": "fallback_job", "type": "noop", "status": "processing", "updated_at": old_ts}
        p.write_text(json.dumps(data), encoding="utf-8")
        reaped = reap_stale_processing_jobs(100, root=self.root)
        self.assertIn("fallback_job", reaped)


class TestUpdateWaitMetricsEdges(unittest.TestCase):
    def test_update_wait_metrics_no_timestamps_returns_inputs_unchanged(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        self.assertEqual(_update_wait_metrics(None, None, now, 7, 42), (7, 42))

    def test_update_wait_metrics_smaller_wait_keeps_existing_oldest(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        nb = now - timedelta(seconds=10)
        self.assertEqual(_update_wait_metrics(nb, None, now, 500, None), (500, None))

    def test_update_wait_metrics_future_not_before_wins_over_past_enqueued_at(self):
        from worker.queue_metrics import _update_wait_metrics

        now = datetime.now(UTC)
        nb = now + timedelta(seconds=90)
        enq = now - timedelta(seconds=1000)
        oldest, next_in = _update_wait_metrics(nb, enq, now, 0, None)
        self.assertEqual(oldest, 0)
        self.assertEqual(next_in, 90)


if __name__ == "__main__":
    unittest.main()
