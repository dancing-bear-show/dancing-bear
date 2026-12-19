"""Job dataclass and the enqueue/list/start/finish/retry/counts queue operations.

Tests for worker/queue_ops.py and worker/queue_metrics.py — covering gaps to reach 80%+ line coverage.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.worker_tests.helpers import QueueRootIsolationMixin

# ---------------------------------------------------------------------------
# Job dataclass
# ---------------------------------------------------------------------------


class TestJobDataclass(unittest.TestCase):
    """Job.to_dict must populate timestamps and return correct structure."""

    def test_to_dict_returns_expected_keys(self):
        from worker.queue_ops import Job

        job = Job(id="abc", type="run_cli", payload={"cmd": ["echo"]})
        d = job.to_dict()
        self.assertEqual(d["id"], "abc")
        self.assertEqual(d["type"], "run_cli")
        self.assertIn("enqueued_at", d)
        self.assertIn("updated_at", d)

    def test_to_dict_fills_enqueued_at_when_empty(self):
        from worker.queue_ops import Job

        job = Job(id="x", type="noop", payload={}, enqueued_at="")
        d = job.to_dict()
        self.assertTrue(d["enqueued_at"])

    def test_to_dict_preserves_existing_enqueued_at(self):
        from worker.queue_ops import Job

        ts = "2025-01-01T00:00:00Z"
        job = Job(id="x", type="noop", payload={}, enqueued_at=ts)
        d = job.to_dict()
        self.assertEqual(d["enqueued_at"], ts)

    def test_to_dict_sets_updated_at(self):
        from worker.queue_ops import Job

        job = Job(id="x", type="noop", payload={})
        d = job.to_dict()
        self.assertRegex(d["updated_at"], r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")

    def test_to_dict_includes_priority(self):
        from worker.queue_ops import Job

        job = Job(id="x", type="noop", payload={}, priority=1)
        d = job.to_dict()
        self.assertEqual(d["priority"], 1)


# ---------------------------------------------------------------------------
# enqueue
# ---------------------------------------------------------------------------


class TestEnqueue(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_enqueue_creates_pending_file(self):
        from worker.queue_ops import Job, enqueue

        job = Job(id="j1", type="noop", payload={})
        path = enqueue(job, root=self.root)
        self.assertTrue(path.exists())
        self.assertEqual(path.parent.name, "pending")

    def test_enqueue_sets_not_before_when_empty(self):
        from worker.queue_ops import Job, enqueue

        job = Job(id="j2", type="noop", payload={}, not_before="")
        enqueue(job, root=self.root)
        p = self.root / "pending" / "j2.json"
        data = json.loads(p.read_text())
        self.assertTrue(data["not_before"])

    def test_enqueue_preserves_not_before_when_set(self):
        from worker.queue_ops import Job, enqueue

        ts = "2099-01-01T00:00:00Z"
        job = Job(id="j3", type="noop", payload={}, not_before=ts)
        enqueue(job, root=self.root)
        p = self.root / "pending" / "j3.json"
        data = json.loads(p.read_text())
        self.assertEqual(data["not_before"], ts)

    def test_enqueue_writes_valid_json(self):
        from worker.queue_ops import Job, enqueue

        job = Job(id="j4", type="noop", payload={"key": "val"})
        path = enqueue(job, root=self.root)
        data = json.loads(path.read_text())
        self.assertEqual(data["type"], "noop")
        self.assertEqual(data["payload"]["key"], "val")

    def test_enqueue_returns_path_object(self):
        from worker.queue_ops import Job, enqueue

        job = Job(id="j5", type="noop", payload={})
        result = enqueue(job, root=self.root)
        self.assertIsInstance(result, Path)


# ---------------------------------------------------------------------------
# _ensure_dirs
# ---------------------------------------------------------------------------


class TestEnsureDirs(unittest.TestCase):
    def test_creates_all_subdirs(self):
        from worker.queue_ops import _ensure_dirs

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "q"
            paths = _ensure_dirs(root)
            for name in ("pending", "processing", "done", "error"):
                self.assertTrue(paths[name].is_dir())


# ---------------------------------------------------------------------------
# list_pending
# ---------------------------------------------------------------------------


class TestListPending(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_empty_queue_returns_empty_list(self):
        from worker.queue_ops import list_pending

        result = list_pending(self.root)
        self.assertEqual(result, [])

    def test_eligible_job_returned(self):
        from worker.queue_ops import Job, enqueue, list_pending

        job = Job(id="p1", type="noop", payload={})
        enqueue(job, root=self.root)
        result = list_pending(self.root)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][1]["id"], "p1")

    def test_future_job_excluded(self):
        from worker.queue_ops import Job, enqueue, list_pending

        future_ts = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        job = Job(id="p2", type="noop", payload={}, not_before=future_ts)
        enqueue(job, root=self.root)
        result = list_pending(self.root)
        self.assertEqual(result, [])

    def test_sorted_by_priority_then_enqueued_at(self):
        from worker.queue_ops import Job, enqueue, list_pending

        job_hi = Job(
            id="hi_pri", type="noop", payload={}, priority=1, enqueued_at="2025-01-01T00:00:00Z"
        )
        job_lo = Job(
            id="lo_pri", type="noop", payload={}, priority=9, enqueued_at="2025-01-01T00:00:00Z"
        )
        enqueue(job_lo, root=self.root)
        enqueue(job_hi, root=self.root)
        result = list_pending(self.root)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0][1]["id"], "hi_pri")

    def test_invalid_not_before_is_skipped_not_run(self):
        """An unparseable not_before means "due date unknown", so the job is
        held rather than run immediately. It previously fell through to
        eligible=True, which silently ran a deliberately deferred job.
        """
        from worker.queue_ops import _ensure_dirs, list_pending

        _ensure_dirs(self.root)
        p = self.root / "pending" / "bad.json"
        p.write_text(
            json.dumps({"id": "bad", "type": "noop", "not_before": "not-a-date"}), encoding="utf-8"
        )
        with self.assertLogs("worker.queue_ops", level="WARNING") as logs:
            result = list_pending(self.root)
        self.assertEqual(result, [])
        self.assertIn("not-a-date", "".join(logs.output))
        # The job stays on disk for inspection rather than being discarded.
        self.assertTrue(p.exists())


# ---------------------------------------------------------------------------
# start_processing
# ---------------------------------------------------------------------------


class TestStartProcessing(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_moves_to_processing(self):
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id="s1", type="noop", payload={})
        pending_path = enqueue(job, root=self.root)
        result = start_processing(pending_path, self.root)
        self.assertIsNotNone(result)
        proc_path, _tok = result
        self.assertIsInstance(proc_path, Path)
        self.assertEqual(proc_path.parent.name, "processing")

    def test_returns_none_when_file_missing(self):
        from worker.queue_ops import _ensure_dirs
        from worker.queue_transitions import start_processing

        _ensure_dirs(self.root)
        nonexistent = self.root / "pending" / "ghost.json"
        result = start_processing(nonexistent, self.root)
        self.assertIsNone(result)

    def test_updates_status_to_processing(self):
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id="s2", type="noop", payload={})
        pending_path = enqueue(job, root=self.root)
        result = start_processing(pending_path, self.root)
        self.assertIsNotNone(result)
        proc_path, _tok = result
        data = json.loads(proc_path.read_text())
        self.assertEqual(data["status"], "processing")

    def test_sets_processing_started_at(self):
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id="s3", type="noop", payload={})
        pending_path = enqueue(job, root=self.root)
        result = start_processing(pending_path, self.root)
        self.assertIsNotNone(result)
        proc_path, _tok = result
        data = json.loads(proc_path.read_text())
        self.assertIn("processing_started_at", data)


# ---------------------------------------------------------------------------
# finish
# ---------------------------------------------------------------------------


class TestFinish(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _enqueue_and_start(self, job_id: str) -> Path:
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id=job_id, type="noop", payload={})
        pending_path = enqueue(job, root=self.root)
        result = start_processing(pending_path, self.root)
        assert result is not None  # nosec B101 - narrows Optional for type checker
        proc_path, _tok = result
        return proc_path

    def test_success_moves_to_done(self):
        from worker.queue_transitions import finish

        proc_path = self._enqueue_and_start("f1")
        done_path = finish(proc_path, success=True, root=self.root)
        self.assertEqual(done_path.parent.name, "done")
        self.assertTrue(done_path.exists())

    def test_failure_moves_to_error(self):
        from worker.queue_transitions import finish

        proc_path = self._enqueue_and_start("f2")
        err_path = finish(proc_path, success=False, error_msg="oops", root=self.root)
        self.assertEqual(err_path.parent.name, "error")
        self.assertTrue(err_path.exists())

    def test_success_sets_status_done(self):
        from worker.queue_transitions import finish

        proc_path = self._enqueue_and_start("f3")
        done_path = finish(proc_path, success=True, root=self.root)
        data = json.loads(done_path.read_text())
        self.assertEqual(data["status"], "done")

    def test_failure_sets_status_error(self):
        from worker.queue_transitions import finish

        proc_path = self._enqueue_and_start("f4")
        err_path = finish(proc_path, success=False, error_msg="bad", root=self.root)
        data = json.loads(err_path.read_text())
        self.assertEqual(data["status"], "error")
        self.assertEqual(data["error"], "bad")

    def test_result_stored_on_success(self):
        from worker.queue_transitions import finish

        proc_path = self._enqueue_and_start("f5")
        done_path = finish(proc_path, success=True, root=self.root, result={"out": 42})
        data = json.loads(done_path.read_text())
        self.assertEqual(data["result"]["out"], 42)

    def test_non_serializable_result_stored_as_string(self):
        from worker.queue_transitions import finish

        class _Unser:
            def __str__(self):
                return "custom"

        proc_path = self._enqueue_and_start("f6")
        done_path = finish(proc_path, success=True, root=self.root, result=_Unser())
        data = json.loads(done_path.read_text())
        self.assertIsInstance(data["result"], str)

    def test_processing_file_removed_after_finish(self):
        from worker.queue_transitions import finish

        proc_path = self._enqueue_and_start("f7")
        finish(proc_path, success=True, root=self.root)
        self.assertFalse(proc_path.exists())


# ---------------------------------------------------------------------------
# retry
# ---------------------------------------------------------------------------


class TestRetry(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _enqueue_and_start(self, job_id: str) -> Path:
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        job = Job(id=job_id, type="noop", payload={})
        pending_path = enqueue(job, root=self.root)
        result = start_processing(pending_path, self.root)
        assert result is not None  # nosec B101 - narrows Optional for type checker
        proc_path, _tok = result
        return proc_path

    def test_retry_moves_back_to_pending(self):
        from worker.queue_transitions import retry

        proc_path = self._enqueue_and_start("r1")
        new_path = retry(proc_path, delay_sec=0, root=self.root)
        self.assertEqual(new_path.parent.name, "pending")

    def test_retry_increments_attempts(self):
        from worker.queue_transitions import retry

        proc_path = self._enqueue_and_start("r2")
        new_path = retry(proc_path, delay_sec=0, root=self.root)
        data = json.loads(new_path.read_text())
        self.assertEqual(data["attempts"], 1)

    def test_retry_sets_not_before_in_future_with_delay(self):
        from worker.queue_transitions import retry

        proc_path = self._enqueue_and_start("r3")
        new_path = retry(proc_path, delay_sec=30, root=self.root)
        data = json.loads(new_path.read_text())
        nb = datetime.fromisoformat(data["not_before"].replace("Z", "+00:00"))
        self.assertGreater(nb, datetime.now(UTC))

    def test_retry_sets_last_error_reason(self):
        from worker.queue_transitions import retry

        proc_path = self._enqueue_and_start("r4")
        new_path = retry(proc_path, delay_sec=0, root=self.root, reason="timed out")
        data = json.loads(new_path.read_text())
        self.assertEqual(data["last_error"], "timed out")

    def test_retry_removes_processing_file(self):
        from worker.queue_transitions import retry

        proc_path = self._enqueue_and_start("r5")
        retry(proc_path, delay_sec=0, root=self.root)
        self.assertFalse(proc_path.exists())


# ---------------------------------------------------------------------------
# counts
# ---------------------------------------------------------------------------


class TestCounts(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_counts_empty_queue(self):
        from worker.queue_metrics import counts

        c = counts(self.root)
        for k in ("pending", "processing", "done", "error"):
            self.assertEqual(c.get(k), 0)

    def test_counts_after_enqueue(self):
        from worker.queue_metrics import counts
        from worker.queue_ops import Job, enqueue

        enqueue(Job(id="c1", type="noop", payload={}), root=self.root)
        c = counts(self.root)
        self.assertEqual(c["pending"], 1)

    def test_counts_return_dict(self):
        from worker.queue_metrics import counts

        c = counts(self.root)
        self.assertIsInstance(c, dict)


# ---------------------------------------------------------------------------
# list_processing and list_error
# ---------------------------------------------------------------------------


class TestListProcessingAndError(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_list_processing_empty(self):
        from worker.queue_ops import list_processing

        self.assertEqual(list_processing(self.root), [])

    def test_list_processing_returns_jobs_in_processing(self):
        from worker.queue_ops import Job, enqueue, list_processing
        from worker.queue_transitions import start_processing

        job = Job(id="lp1", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        start_processing(pending, self.root)
        result = list_processing(self.root)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][1]["id"], "lp1")

    def test_list_error_empty(self):
        from worker.queue_ops import list_error

        self.assertEqual(list_error(self.root), [])

    def test_list_error_returns_failed_jobs(self):
        from worker.queue_ops import Job, enqueue, list_error
        from worker.queue_transitions import finish, start_processing

        job = Job(id="le1", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        claim = start_processing(pending, self.root)
        assert claim is not None  # nosec B101 - narrows Optional for type checker
        proc, _tok = claim
        finish(proc, success=False, error_msg="fail", root=self.root)
        result = list_error(self.root)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][1]["id"], "le1")
