"""requeue_error, status, find_job_path_by_id, purge and reap_stale_processing_jobs.

Tests for worker/queue_ops.py and worker/queue_metrics.py — covering gaps to reach 80%+ line coverage.
"""

from __future__ import annotations

import json
import os
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.worker_tests.helpers import QueueRootIsolationMixin

# ---------------------------------------------------------------------------
# requeue_error
# ---------------------------------------------------------------------------


class TestRequeueError(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _make_error_job(self, job_id: str) -> Path:
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import finish, start_processing

        job = Job(id=job_id, type="noop", payload={})
        p = enqueue(job, root=self.root)
        claim = start_processing(p, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc, _tok = claim
        result = finish(proc, success=False, error_msg="boom", root=self.root)
        assert result is not None  # nosec B101 - narrows Optional for mypy
        return result

    def test_requeue_error_moves_to_pending(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re1")
        new_path = requeue_error(err_path, root=self.root)
        self.assertEqual(new_path.parent.name, "pending")

    def test_requeue_error_resets_status_to_pending(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re2")
        new_path = requeue_error(err_path, root=self.root)
        data = json.loads(new_path.read_text())
        self.assertEqual(data["status"], "pending")

    def test_requeue_error_reset_attempts(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re3")
        new_path = requeue_error(err_path, root=self.root, reset_attempts=True)
        data = json.loads(new_path.read_text())
        self.assertEqual(data["attempts"], 0)

    def test_requeue_error_preserves_attempts_without_reset(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re4")
        data = json.loads(err_path.read_text())
        data["attempts"] = 2
        err_path.write_text(json.dumps(data), encoding="utf-8")
        new_path = requeue_error(err_path, root=self.root, reset_attempts=False)
        result = json.loads(new_path.read_text())
        self.assertEqual(result["attempts"], 2)

    def test_requeue_error_sets_new_max_attempts(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re5")
        new_path = requeue_error(err_path, root=self.root, new_max_attempts=10)
        data = json.loads(new_path.read_text())
        self.assertEqual(data["max_attempts"], 10)

    def test_requeue_error_strips_error_field(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re6")
        new_path = requeue_error(err_path, root=self.root)
        data = json.loads(new_path.read_text())
        self.assertNotIn("error", data)
        self.assertIn("last_error", data)

    def test_requeue_error_removes_old_file(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re7")
        requeue_error(err_path, root=self.root)
        self.assertFalse(err_path.exists())

    def test_requeue_error_with_delay(self):
        from worker.queue_maintenance import requeue_error

        err_path = self._make_error_job("re8")
        new_path = requeue_error(err_path, delay_sec=60, root=self.root)
        data = json.loads(new_path.read_text())
        nb = datetime.fromisoformat(data["not_before"].replace("Z", "+00:00"))
        self.assertGreater(nb, datetime.now(UTC))


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


class TestStatus(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_status_returns_expected_keys(self):
        from worker.queue_metrics import status

        s = status(self.root)
        for key in (
            "counts",
            "pending_by_priority",
            "oldest_pending_wait_sec",
            "next_scheduled_in_sec",
            "processing_oldest_age_sec",
            "recent_error_ids",
            "root",
        ):
            self.assertIn(key, s)

    def test_status_empty_queue(self):
        from worker.queue_metrics import status

        s = status(self.root)
        self.assertEqual(s["oldest_pending_wait_sec"], 0)
        self.assertIsNone(s["next_scheduled_in_sec"])
        self.assertEqual(s["recent_error_ids"], [])

    def test_status_counts_jobs(self):
        from worker.queue_metrics import status
        from worker.queue_ops import Job, enqueue

        enqueue(Job(id="st1", type="noop", payload={}), root=self.root)
        s = status(self.root)
        self.assertEqual(s["counts"]["pending"], 1)

    def test_status_recent_error_ids(self):
        from worker.queue_metrics import status
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import finish, start_processing

        job = Job(id="sterr1", type="noop", payload={})
        p = enqueue(job, root=self.root)
        claim = start_processing(p, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc, _tok = claim
        finish(proc, success=False, error_msg="fail", root=self.root)
        s = status(self.root)
        self.assertIn("sterr1", s["recent_error_ids"])

    def test_status_root_matches(self):
        from worker.queue_metrics import status

        s = status(self.root)
        self.assertEqual(s["root"], str(self.root))

    def test_status_pending_by_priority(self):
        from worker.queue_metrics import status
        from worker.queue_ops import Job, enqueue

        enqueue(Job(id="spri1", type="noop", payload={}, priority=1), root=self.root)
        enqueue(Job(id="spri2", type="noop", payload={}, priority=1), root=self.root)
        s = status(self.root)
        by_pri = s["pending_by_priority"]
        self.assertEqual(by_pri.get("1"), 2)

    def test_status_next_scheduled_in_sec_for_future_job(self):
        from worker.queue_metrics import status
        from worker.queue_ops import Job, enqueue

        future_ts = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        enqueue(Job(id="sfut", type="noop", payload={}, not_before=future_ts), root=self.root)
        s = status(self.root)
        self.assertIsNotNone(s["next_scheduled_in_sec"])
        self.assertGreater(s["next_scheduled_in_sec"], 0)

    def test_status_oldest_pending_wait_populated(self):
        from worker.queue_metrics import status
        from worker.queue_ops import _ensure_dirs

        _ensure_dirs(self.root)
        # Write a job with a past not_before to force wait > 0
        p = self.root / "pending" / "past_job.json"
        past_ts = (datetime.now(UTC) - timedelta(seconds=100)).strftime("%Y-%m-%dT%H:%M:%SZ")
        p.write_text(
            json.dumps(
                {
                    "id": "past_job",
                    "type": "noop",
                    "priority": 5,
                    "not_before": past_ts,
                    "enqueued_at": past_ts,
                }
            ),
            encoding="utf-8",
        )
        s = status(self.root)
        self.assertGreater(s["oldest_pending_wait_sec"], 0)


# ---------------------------------------------------------------------------
# find_job_path_by_id
# ---------------------------------------------------------------------------


class TestFindJobPathById(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_finds_pending_job(self):
        from worker.queue_ops import Job, enqueue, find_job_path_by_id

        enqueue(Job(id="fj1", type="noop", payload={}), root=self.root)
        p = find_job_path_by_id("fj1", root=self.root)
        self.assertIsNotNone(p)
        self.assertEqual(p.parent.name, "pending")

    def test_finds_done_job(self):
        from worker.queue_ops import Job, enqueue, find_job_path_by_id
        from worker.queue_transitions import finish, start_processing

        job = Job(id="fj2", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc, _tok = claim
        finish(proc, success=True, root=self.root)
        p = find_job_path_by_id("fj2", root=self.root)
        self.assertIsNotNone(p)
        self.assertEqual(p.parent.name, "done")

    def test_finds_error_job(self):
        from worker.queue_ops import Job, enqueue, find_job_path_by_id
        from worker.queue_transitions import finish, start_processing

        job = Job(id="fj3", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc, _tok = claim
        finish(proc, success=False, error_msg="fail", root=self.root)
        p = find_job_path_by_id("fj3", root=self.root)
        self.assertIsNotNone(p)
        self.assertEqual(p.parent.name, "error")

    def test_returns_none_for_missing_job(self):
        from worker.queue_ops import _ensure_dirs, find_job_path_by_id

        _ensure_dirs(self.root)
        p = find_job_path_by_id("no-such-id", root=self.root)
        self.assertIsNone(p)


# ---------------------------------------------------------------------------
# purge
# ---------------------------------------------------------------------------


class TestPurge(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _make_old_file(self, folder: str, job_id: str, age_sec: int = 3600) -> Path:
        from worker.queue_ops import _ensure_dirs

        paths = _ensure_dirs(self.root)
        p = paths[folder] / f"{job_id}.json"
        p.write_text(json.dumps({"id": job_id, "type": "noop"}), encoding="utf-8")
        past = time.time() - age_sec
        os.utime(p, (past, past))
        return p

    def test_purge_removes_old_done_jobs(self):
        from worker.queue_maintenance import purge

        p = self._make_old_file("done", "old1", age_sec=3600)
        result = purge(1800, root=self.root, folders=["done"])
        self.assertEqual(result["done"], 1)
        self.assertFalse(p.exists())

    def test_purge_removes_old_error_jobs(self):
        from worker.queue_maintenance import purge

        p = self._make_old_file("error", "olderr1", age_sec=3600)
        result = purge(1800, root=self.root, folders=["error"])
        self.assertEqual(result["error"], 1)
        self.assertFalse(p.exists())

    def test_purge_skips_recent_files(self):
        from worker.queue_maintenance import purge

        p = self._make_old_file("done", "recent1", age_sec=10)
        result = purge(3600, root=self.root, folders=["done"])
        self.assertEqual(result["done"], 0)
        self.assertTrue(p.exists())

    def test_purge_defaults_to_done_and_error(self):
        from worker.queue_maintenance import purge
        from worker.queue_ops import _ensure_dirs

        _ensure_dirs(self.root)
        result = purge(1800, root=self.root)
        self.assertIn("done", result)
        self.assertIn("error", result)

    def test_purge_returns_zero_for_empty_folder(self):
        from worker.queue_maintenance import purge

        result = purge(1800, root=self.root, folders=["done"])
        self.assertEqual(result["done"], 0)

    def test_purge_dry_run_counts_without_deleting(self):
        from worker.queue_maintenance import purge

        old = self._make_old_file("done", "dry1", age_sec=7200)
        recent = self._make_old_file("done", "dry2", age_sec=10)
        result = purge(3600, root=self.root, folders=["done"], dry_run=True)
        self.assertEqual(result["done"], 1)
        self.assertTrue(old.exists())
        self.assertTrue(recent.exists())

    def test_purge_dry_run_creates_no_queue_folders(self):
        from worker.queue_maintenance import purge

        root = self.root / "fresh-root"
        result = purge(
            3600, root=root, folders=["pending", "processing", "done", "error"], dry_run=True
        )
        self.assertEqual(result, {"pending": 0, "processing": 0, "done": 0, "error": 0})
        self.assertFalse(root.exists(), "a dry run created the queue root or its folders")

    def test_purge_still_creates_queue_folders(self):
        from worker.queue_maintenance import purge

        root = self.root / "fresh-root"
        purge(3600, root=root, folders=["done"])
        self.assertEqual(
            sorted(p.name for p in root.iterdir()), ["done", "error", "pending", "processing"]
        )

    def test_purge_multiple_old_files(self):
        from worker.queue_maintenance import purge

        p1 = self._make_old_file("done", "multi1", age_sec=7200)
        p2 = self._make_old_file("done", "multi2", age_sec=7200)
        result = purge(3600, root=self.root, folders=["done"])
        self.assertEqual(result["done"], 2)
        self.assertFalse(p1.exists())
        self.assertFalse(p2.exists())


# ---------------------------------------------------------------------------
# reap_stale_processing_jobs
# ---------------------------------------------------------------------------


class TestReapStaleProcessingJobs(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_reap_moves_stale_job_to_pending(self):
        from worker.queue_maintenance import reap_stale_processing_jobs
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id="reap1", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc_path, _tok = claim
        old_ts = (datetime.now(UTC) - timedelta(seconds=200)).strftime("%Y-%m-%dT%H:%M:%SZ")
        data = json.loads(proc_path.read_text())
        data["processing_started_at"] = old_ts
        proc_path.write_text(json.dumps(data), encoding="utf-8")
        past = time.time() - 200
        os.utime(proc_path, (past, past))

        reaped = reap_stale_processing_jobs(100, root=self.root)
        self.assertIn("reap1", reaped)
        self.assertTrue((self.root / "pending" / "reap1.json").exists())

    def test_reap_skips_job_within_timeout(self):
        from worker.queue_maintenance import reap_stale_processing_jobs
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id="norap1", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc_path, _tok = claim
        past = time.time() - 5
        os.utime(proc_path, (past, past))
        reaped = reap_stale_processing_jobs(300, root=self.root)
        self.assertNotIn("norap1", reaped)

    def test_reap_skips_when_timeout_zero(self):
        from worker.queue_maintenance import reap_stale_processing_jobs
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id="norap2", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc_path, _tok = claim
        past = time.time() - 10000
        os.utime(proc_path, (past, past))
        reaped = reap_stale_processing_jobs(0, root=self.root)
        self.assertNotIn("norap2", reaped)

    def test_reap_uses_per_job_timeout_override(self):
        from worker.queue_maintenance import reap_stale_processing_jobs
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id="pertob", type="noop", payload={}, timeout_sec=30)
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc_path, _tok = claim
        old_ts = (datetime.now(UTC) - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        data = json.loads(proc_path.read_text())
        data["processing_started_at"] = old_ts
        data["timeout_sec"] = 30
        proc_path.write_text(json.dumps(data), encoding="utf-8")
        # daemon-level timeout=0 but per-job=30; age=60 > 30 so should be reaped
        reaped = reap_stale_processing_jobs(0, root=self.root)
        self.assertIn("pertob", reaped)

    def test_reap_job_with_no_start_time_uses_mtime(self):
        from worker.queue_maintenance import reap_stale_processing_jobs
        from worker.queue_ops import _ensure_dirs

        _ensure_dirs(self.root)
        p = self.root / "processing" / "mtime_job.json"
        data = {"id": "mtime_job", "type": "noop", "status": "processing"}
        p.write_text(json.dumps(data), encoding="utf-8")
        # No processing_started_at — only mtime matters
        past = time.time() - 500
        os.utime(p, (past, past))
        reaped = reap_stale_processing_jobs(200, root=self.root)
        self.assertIn("mtime_job", reaped)

    def test_reap_returns_empty_when_no_processing_jobs(self):
        from worker.queue_maintenance import reap_stale_processing_jobs
        from worker.queue_ops import _ensure_dirs

        _ensure_dirs(self.root)
        reaped = reap_stale_processing_jobs(60, root=self.root)
        self.assertEqual(reaped, [])
