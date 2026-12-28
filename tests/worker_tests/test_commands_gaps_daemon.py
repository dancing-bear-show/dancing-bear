"""Tests for worker/commands.py: daemon runner tick, batch, daemon loop."""

from __future__ import annotations

import json
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from tests.worker_tests.helpers import QueueRootIsolationMixin

# ---------------------------------------------------------------------------
# DaemonRunner
# ---------------------------------------------------------------------------


class TestDaemonRunnerTick(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _make_runner(self, **config_kwargs):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner

        q.QUEUE_ROOT = self.root
        cfg = WorkerConfig(**config_kwargs)
        proc = MagicMock(spec=JobProcessor)
        proc.process_one.return_value = 1
        runner = DaemonRunner(cfg, proc)
        return runner, proc

    def test_tick_returns_zero_on_empty_queue(self):
        from worker import queue_ops as q
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        runner, _ = self._make_runner()
        with (
            patch("worker.daemon_support._reap_stale_unowned"),
            patch("worker.queue_ops.list_pending", return_value=[]),
        ):
            result = runner.tick()
        self.assertEqual(result, 0)

    def test_tick_processes_pending_job(self):
        from worker import queue_ops as q
        from worker import queue_transitions as qt
        from worker.queue_ops import Job, enqueue

        q.QUEUE_ROOT = self.root
        pending_path = enqueue(Job(id="tick1", type="noop", payload={}), root=self.root)
        job_data = json.loads(pending_path.read_text())
        runner, mock_proc = self._make_runner()
        # Patch list_pending to use test root so tick finds the job
        with (
            patch("worker.daemon_support._reap_stale_unowned"),
            patch("worker.queue_ops.list_pending", return_value=[(pending_path, job_data)]),
        ):
            result = runner.tick()
        # tick() returns before its threads run; join them before asserting.
        _join_live_threads(self, runner)
        self.assertEqual(result, 1)
        # tick() claims the job itself, then hands the thread the processing/ path.
        proc = self.root / "processing" / "tick1.json"
        token = qt.claim_token(proc)
        self.assertTrue(token, "start_processing must record a claim token")
        mock_proc.process_claimed.assert_called_once_with(proc, job_data, claim_token=token)
        mock_proc.process_one.assert_not_called()

    def test_run_once_returns_zero(self):
        from worker import queue_ops as q
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        runner, _ = self._make_runner()
        with patch("worker.queue_maintenance.reap_stale_processing_jobs"):
            result = runner.run_once()
        self.assertEqual(result, 0)

    def test_calculate_allowed_jobs_no_inflight_cap(self):
        runner, _ = self._make_runner(max_per_tick=5, max_inflight=0)
        result = runner._calculate_allowed_jobs()
        self.assertEqual(result, 5)

    def test_calculate_allowed_jobs_with_inflight_cap(self):
        from worker import queue_ops as q

        q.QUEUE_ROOT = self.root
        runner, _ = self._make_runner(max_per_tick=5, max_inflight=3)
        # No jobs in processing, so all 3 slots available (min of 5 and 3-0=3)
        with patch("worker.daemon_support._processing_stems", return_value=set()):
            result = runner._calculate_allowed_jobs()
        self.assertEqual(result, 3)

    def test_calculate_allowed_jobs_inflight_cap_at_limit(self):
        from worker import queue_ops as q

        q.QUEUE_ROOT = self.root
        runner, _ = self._make_runner(max_per_tick=5, max_inflight=3)
        # 3 already processing, so 0 slots
        with patch("worker.daemon_support._processing_stems", return_value={"a", "b", "c"}):
            result = runner._calculate_allowed_jobs()
        self.assertEqual(result, 0)

    def test_tick_respects_allowed_cap(self):
        from worker import queue_ops as q
        from worker.queue_ops import Job, enqueue

        q.QUEUE_ROOT = self.root
        paths_and_data = []
        for i in range(5):
            p = enqueue(Job(id=f"cap{i}", type="noop", payload={}), root=self.root)
            paths_and_data.append((p, json.loads(p.read_text())))
        runner, mock_proc = self._make_runner(max_per_tick=2)
        with (
            patch("worker.daemon_support._reap_stale_unowned"),
            patch("worker.queue_ops.list_pending", return_value=paths_and_data),
        ):
            result = runner.tick()
        # Join before asserting, or a count of 0 (threads not yet run) passes.
        _join_live_threads(self, runner)
        self.assertEqual(result, 2)
        self.assertEqual(mock_proc.process_claimed.call_count, 2)


def _join_live_threads(test: unittest.TestCase, runner: Any, timeout: float = 5.0) -> None:
    """Join every thread a non-blocking tick() started, failing if one hangs."""
    for stem, (thread, _tok) in list(runner._live_threads.items()):
        thread.join(timeout=timeout)
        test.assertFalse(thread.is_alive(), f"worker thread for {stem} never finished")


class TestDaemonRunnerProcessBatch(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_process_batch_runs_in_threads(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)

        enqueue(Job(id="th1", type="noop", payload={}), root=self.root)
        enqueue(Job(id="th2", type="noop", payload={}), root=self.root)

        cfg = WorkerConfig()
        mock_proc = MagicMock(spec=JobProcessor)
        mock_proc.process_one.return_value = 1
        runner = DaemonRunner(cfg, mock_proc)

        items = [
            (Path(self.root / "pending" / "th1.json"), {"id": "th1"}),
            (Path(self.root / "pending" / "th2.json"), {"id": "th2"}),
        ]
        result = runner._process_batch(items)
        self.assertEqual(result, 2)

    def test_process_batch_with_per_job_timeout(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)

        cfg = WorkerConfig(job_timeout=5)
        mock_proc = MagicMock(spec=JobProcessor)
        mock_proc.process_one.return_value = 1
        runner = DaemonRunner(cfg, mock_proc)

        items = [(Path(self.root / "pending" / "pt1.json"), {"id": "pt1", "timeout_sec": 10})]
        result = runner._process_batch(items)
        self.assertEqual(result, 1)


def _start_failing_on_second() -> Any:
    """Thread.start stand-in that raises on its 2nd call only (lock-guarded counter).

    Patching Thread.start is process-wide: "2nd call" is deterministic only because
    nothing else starts a thread in that window in a serial unittest run.
    """
    real_start = threading.Thread.start
    counter = {"n": 0}
    lock = threading.Lock()

    def _start(thread: threading.Thread) -> None:
        with lock:
            counter["n"] += 1
            n = counter["n"]
        if n == 2:
            raise RuntimeError("can't start new thread")
        real_start(thread)

    return _start


class TestDaemonRunnerProcessBatchFailures(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _runner(self, process_one, **config_kwargs):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        proc = MagicMock(spec=JobProcessor)
        proc.process_one.side_effect = process_one
        return DaemonRunner(WorkerConfig(**config_kwargs), proc)

    def _items(self, *stems):
        return [(Path(self.root / "pending" / f"{s}.json"), {"id": s}) for s in stems]

    def test_process_batch_counts_job_raising_outside_handler_and_logs(self):
        def _process_one(path, _data):
            if path.stem == "boom":
                raise OSError("queue io broke")
            return 1

        runner = self._runner(_process_one)
        with self.assertLogs("worker.job_runtime", "ERROR") as logs:
            result = runner._process_batch(self._items("ok", "boom"))
        self.assertEqual(result, 2)
        self.assertIn("worker job boom raised outside the handler", logs.output[0])

    def test_process_batch_start_failure_skips_unstarted_job_and_returns_started_count(self):
        runner = self._runner(lambda _p, _d: 1)
        with (
            patch.object(threading.Thread, "start", _start_failing_on_second()),
            self.assertLogs("worker.job_runtime", "ERROR") as logs,
        ):
            result = runner._process_batch(self._items("a", "b", "c"))
        self.assertEqual(result, 1)
        self.assertEqual(runner.processor.process_one.call_count, 1)
        self.assertIn("worker thread for job b failed to start", logs.output[0])

    def test_process_batch_start_failure_with_job_timeout_still_joins_started_jobs(self):
        runner = self._runner(lambda _p, _d: 1, job_timeout=5)
        with (
            patch.object(threading.Thread, "start", _start_failing_on_second()),
            patch.object(runner, "_join_with_timeout", wraps=runner._join_with_timeout) as join,
            self.assertLogs("worker.job_runtime", "ERROR"),
        ):
            result = runner._process_batch(self._items("a", "b"))
        self.assertEqual(result, 1)
        join.assert_called_once()
        threads, timeouts = join.call_args.args
        self.assertEqual(len(threads), 1)
        self.assertIsInstance(threads[0], threading.Thread)
        self.assertEqual(timeouts, [5])


class TestDaemonRunnerDaemon(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_run_daemon_stops_on_keyboard_interrupt(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner

        q.QUEUE_ROOT = self.root

        cfg = WorkerConfig(interval=0.01)
        mock_proc = MagicMock(spec=JobProcessor)
        mock_proc.process_one.return_value = 0
        runner = DaemonRunner(cfg, mock_proc)

        tick_count = [0]

        def _tick_raising():
            tick_count[0] += 1
            if tick_count[0] >= 2:
                raise KeyboardInterrupt()
            return 0

        with (
            patch.object(runner, "tick", side_effect=_tick_raising),
            patch("worker.job_runtime.repo_root", return_value=Path(self.tmp.name)),
            patch("os.chdir"),
        ):
            result = runner.run_daemon()

        self.assertEqual(result, 0)

    def test_run_daemon_chdirs_to_repo_root(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner

        q.QUEUE_ROOT = self.root

        cfg = WorkerConfig(interval=0.01)
        mock_proc = MagicMock(spec=JobProcessor)
        runner = DaemonRunner(cfg, mock_proc)

        with (
            patch.object(runner, "tick", side_effect=KeyboardInterrupt),
            patch("worker.job_runtime.repo_root", return_value=Path("/fake/repo")),
            patch("os.chdir") as mock_chdir,
        ):
            runner.run_daemon()

        mock_chdir.assert_called_once_with("/fake/repo")
