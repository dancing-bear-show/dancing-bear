"""Tests for worker/commands.py: requeue-errors, retry, purge, join_with_timeout."""

from __future__ import annotations

import argparse
import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.worker_tests.helpers import QueueRootIsolationMixin

# ---------------------------------------------------------------------------
# RequeueErrorsCommand
# ---------------------------------------------------------------------------


class TestRequeueErrorsCommand(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _make_error_job(
        self, job_id: str, updated_at: str | None = None, error: str = "boom"
    ) -> Path:
        from worker import queue_ops as q
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        p = self.root / "error" / f"{job_id}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "id": job_id,
                    "type": "noop",
                    "payload": {},
                    "status": "error",
                    "updated_at": updated_at or "2025-01-01T00:00:00Z",
                    "error": error,
                }
            ),
            encoding="utf-8",
        )
        return p

    def test_requeue_errors_all(self):
        from worker import queue_ops as q
        from worker.commands import RequeueErrorsCommand

        q.QUEUE_ROOT = self.root
        self._make_error_job("e1")
        self._make_error_job("e2")

        args = argparse.Namespace(
            limit=None, delay=0, reset_attempts=False, new_max_attempts=None, since=None, match=[]
        )
        with patch("worker.commands.emit_one") as mock_emit:
            rc = RequeueErrorsCommand.run(args)

        self.assertEqual(rc, 0)
        mock_emit.assert_called_once()
        emitted = mock_emit.call_args[0][0]
        self.assertEqual(emitted["requeued"], 2)

    def test_requeue_errors_with_limit(self):
        from worker import queue_ops as q
        from worker.commands import RequeueErrorsCommand

        q.QUEUE_ROOT = self.root
        self._make_error_job("e3")
        self._make_error_job("e4")
        self._make_error_job("e5")

        args = argparse.Namespace(
            limit=1, delay=0, reset_attempts=False, new_max_attempts=None, since=None, match=[]
        )
        with patch("worker.commands.emit_one") as mock_emit:
            RequeueErrorsCommand.run(args)

        emitted = mock_emit.call_args[0][0]
        self.assertEqual(emitted["requeued"], 1)

    def test_apply_since_filter_passes_recent(self):
        from worker.commands import RequeueErrorsCommand

        recent_ts = (datetime.now(UTC) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items = [(Path("/tmp/x.json"), {"updated_at": recent_ts})]  # nosec B108
        result = RequeueErrorsCommand._apply_since_filter(items, "9m")
        self.assertEqual(len(result), 1)

    def test_apply_since_filter_excludes_old(self):
        from worker.commands import RequeueErrorsCommand

        old_ts = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items = [(Path("/tmp/x.json"), {"updated_at": old_ts})]  # nosec B108
        result = RequeueErrorsCommand._apply_since_filter(items, "9m")
        self.assertEqual(len(result), 0)

    def test_apply_since_filter_no_since_returns_all(self):
        from worker.commands import RequeueErrorsCommand

        items = [(Path("/tmp/x.json"), {"updated_at": "2025-01-01T00:00:00Z"})]  # nosec B108
        result = RequeueErrorsCommand._apply_since_filter(items, None)
        self.assertEqual(len(result), 1)

    def test_apply_match_filter_matches_content(self):
        from worker.commands import RequeueErrorsCommand

        items = [
            (Path("/tmp/a.json"), {"error": "timeout error"}),  # nosec B108
            (Path("/tmp/b.json"), {"error": "connection refused"}),  # nosec B108
        ]
        result = RequeueErrorsCommand._apply_match_filter(items, ["timeout"])
        self.assertEqual(len(result), 1)
        self.assertIn("timeout", result[0][1]["error"])

    def test_apply_match_filter_no_match_terms_returns_all(self):
        from worker.commands import RequeueErrorsCommand

        items = [(Path("/tmp/x.json"), {"error": "anything"})]  # nosec B108
        result = RequeueErrorsCommand._apply_match_filter(items, [])
        self.assertEqual(len(result), 1)

    def test_apply_since_filter_bad_window_returns_all(self):
        from worker.commands import RequeueErrorsCommand

        items = [(Path("/tmp/x.json"), {"updated_at": "2025-01-01T00:00:00Z"})]  # nosec B108
        # parse_window will raise on "invalid", so returns all
        result = RequeueErrorsCommand._apply_since_filter(items, "invalid-window")
        self.assertEqual(len(result), 1)

    def test_requeue_errors_with_match(self):
        from worker import queue_ops as q
        from worker.commands import RequeueErrorsCommand

        q.QUEUE_ROOT = self.root
        self._make_error_job("em1", error="timeout error")
        self._make_error_job("em2", error="connection failed")

        args = argparse.Namespace(
            limit=None,
            delay=0,
            reset_attempts=False,
            new_max_attempts=None,
            since=None,
            match=["timeout"],
        )
        with patch("worker.commands.emit_one") as mock_emit:
            RequeueErrorsCommand.run(args)

        emitted = mock_emit.call_args[0][0]
        self.assertEqual(emitted["requeued"], 1)

    def test_requeue_errors_empty_error_dir_requeues_nothing(self):
        from worker import queue_ops as q
        from worker.commands import RequeueErrorsCommand

        q.QUEUE_ROOT = self.root
        args = argparse.Namespace(
            limit=None, delay=0, reset_attempts=False, new_max_attempts=None, since=None, match=[]
        )
        with patch("worker.commands.emit_one") as mock_emit:
            rc = RequeueErrorsCommand.run(args)

        self.assertEqual(rc, 0)
        mock_emit.assert_called_once_with({"requeued": 0, "paths": []})

    def test_requeue_errors_match_nothing_leaves_errors_in_place(self):
        from worker import queue_ops as q
        from worker.commands import RequeueErrorsCommand

        q.QUEUE_ROOT = self.root
        err = self._make_error_job("nm1", error="connection failed")

        args = argparse.Namespace(
            limit=None,
            delay=0,
            reset_attempts=False,
            new_max_attempts=None,
            since=None,
            match=["no-such-text"],
        )
        with patch("worker.commands.emit_one") as mock_emit:
            RequeueErrorsCommand.run(args)
        self.assertEqual(mock_emit.call_args[0][0], {"requeued": 0, "paths": []})
        self.assertTrue(err.exists())
        self.assertFalse((self.root / "pending" / "nm1.json").exists())

        # Positive control: a matching term does requeue the same job.
        args.match = ["connection"]
        with patch("worker.commands.emit_one") as mock_emit:
            RequeueErrorsCommand.run(args)
        self.assertEqual(mock_emit.call_args[0][0]["requeued"], 1)
        self.assertTrue((self.root / "pending" / "nm1.json").exists())

    def test_apply_match_filter_requires_every_term(self):
        from worker.commands import RequeueErrorsCommand

        both = (Path("/tmp/both.json"), {"error": "timeout on host-a"})  # nosec B108
        one = (Path("/tmp/one.json"), {"error": "timeout on host-b"})  # nosec B108
        result = RequeueErrorsCommand._apply_match_filter([both, one], ["timeout", "host-a"])
        self.assertEqual(result, [both])
        # Positive control: dropping the second term accepts both.
        self.assertEqual(
            RequeueErrorsCommand._apply_match_filter([both, one], ["timeout"]), [both, one]
        )

    def test_apply_match_filter_is_case_insensitive(self):
        from worker.commands import RequeueErrorsCommand

        item = (Path("/tmp/x.json"), {"error": "TimeOut"})  # nosec B108
        self.assertEqual(RequeueErrorsCommand._apply_match_filter([item], ["TIMEOUT"]), [item])
        self.assertEqual(RequeueErrorsCommand._apply_match_filter([item], ["refused"]), [])

    def test_apply_match_filter_unserializable_record_falls_back_to_str(self):
        from worker.commands import RequeueErrorsCommand

        item = (Path("/tmp/x.json"), {"error": {"unserializable-marker"}})  # nosec B108
        self.assertEqual(
            RequeueErrorsCommand._apply_match_filter([item], ["unserializable-marker"]), [item]
        )
        self.assertEqual(RequeueErrorsCommand._apply_match_filter([item], ["absent"]), [])


# ---------------------------------------------------------------------------
# RetryCommand
# ---------------------------------------------------------------------------


class TestRetryCommand(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def _make_error_job(self, job_id: str) -> Path:
        from worker import queue_ops as q
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        p = self.root / "error" / f"{job_id}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "id": job_id,
                    "type": "noop",
                    "payload": {},
                    "status": "error",
                    "error": "boom",
                }
            ),
            encoding="utf-8",
        )
        return p

    def test_retry_command_success(self):
        from worker import queue_ops as q
        from worker.commands import RetryCommand

        q.QUEUE_ROOT = self.root
        self._make_error_job("retry1")

        args = argparse.Namespace(id="retry1", delay=0, reset_attempts=True, new_max_attempts=None)
        with patch("worker.commands.emit_one"):
            rc = RetryCommand.run(args)

        self.assertEqual(rc, 0)
        self.assertTrue((self.root / "pending" / "retry1.json").exists())

    def test_retry_command_job_not_in_error_raises_cli_error(self):
        from core.cli_errors import CLIError
        from worker import queue_ops as q
        from worker.commands import RetryCommand
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        # Job is in pending, not error
        enqueue(Job(id="notinerr", type="noop", payload={}), root=self.root)

        args = argparse.Namespace(
            id="notinerr", delay=0, reset_attempts=False, new_max_attempts=None
        )
        with self.assertRaises(CLIError):
            RetryCommand.run(args)

    def test_retry_command_missing_job_raises_cli_error(self):
        from core.cli_errors import CLIError
        from worker import queue_ops as q
        from worker.commands import RetryCommand
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)

        args = argparse.Namespace(
            id="no-such-job", delay=0, reset_attempts=False, new_max_attempts=None
        )
        with self.assertRaises(CLIError):
            RetryCommand.run(args)

    def test_retry_command_emits_requeued(self):
        from worker import queue_ops as q
        from worker.commands import RetryCommand

        q.QUEUE_ROOT = self.root
        self._make_error_job("retry2")

        emitted = {}

        def capture(data):
            emitted.update(data)

        args = argparse.Namespace(id="retry2", delay=0, reset_attempts=False, new_max_attempts=None)
        with patch("worker.commands.emit_one", side_effect=capture):
            RetryCommand.run(args)

        self.assertTrue(emitted["requeued"])
        self.assertIn("path", emitted)


# ---------------------------------------------------------------------------
# PurgeCommand
# ---------------------------------------------------------------------------


class TestPurgeCommand(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_purge_command_returns_zero(self):
        from worker import queue_ops as q
        from worker.commands import PurgeCommand

        q.QUEUE_ROOT = self.root

        args = argparse.Namespace(older_than="30d", folders="done,error")
        with patch("worker.commands.emit_one"):
            rc = PurgeCommand.run(args)

        self.assertEqual(rc, 0)

    def test_purge_command_emits_counts(self):
        from worker import queue_ops as q
        from worker.commands import PurgeCommand

        q.QUEUE_ROOT = self.root

        emitted = {}

        def capture(data):
            emitted.update(data)

        args = argparse.Namespace(older_than="30d", folders="done")
        with patch("worker.commands.emit_one", side_effect=capture):
            PurgeCommand.run(args)

        self.assertIn("done", emitted)

    def test_purge_command_parses_folder_list(self):
        from worker import queue_ops as q
        from worker.commands import PurgeCommand

        q.QUEUE_ROOT = self.root

        called_with = {}

        def _fake_purge(secs, root, folders, dry_run):
            called_with["folders"] = folders
            return {"done": 0, "error": 0}

        args = argparse.Namespace(older_than="7d", folders="done,error")
        with (
            patch("worker.queue_maintenance.purge", side_effect=_fake_purge),
            patch("worker.commands.emit_one"),
        ):
            PurgeCommand.run(args)

        self.assertIn("done", called_with["folders"])
        self.assertIn("error", called_with["folders"])

    def _run_purge(self, **kwargs) -> tuple[dict, MagicMock, MagicMock]:
        """Run PurgeCommand with qm.purge and prune_responses mocked; return
        (emitted result, qm.purge mock, prune_responses mock)."""
        from worker.commands import PurgeCommand

        emitted: dict = {}
        with (
            patch(
                "worker.queue_maintenance.purge",
                side_effect=lambda secs, root, folders, dry_run: dict.fromkeys(
                    folders or ["done", "error"], 0
                ),
            ) as purge,
            patch("worker.qwen.responses.prune_responses", return_value=3) as prune,
            patch("worker.commands.emit_one", side_effect=emitted.update),
        ):
            rc = PurgeCommand.run(argparse.Namespace(**kwargs))
        self.assertEqual(rc, 0)
        return emitted, purge, prune

    def test_purge_qwen_responses_only_skips_queue_purge(self):
        emitted, purge, prune = self._run_purge(older_than="14d", folders="qwen-responses")

        prune.assert_called_once_with(14 * 86400, dry_run=False)
        purge.assert_not_called()
        self.assertEqual(emitted, {"qwen-responses": 3})

    def test_purge_done_and_qwen_responses_runs_both(self):
        emitted, purge, prune = self._run_purge(older_than="7d", folders="done,qwen-responses")

        prune.assert_called_once_with(7 * 86400, dry_run=False)
        purge.assert_called_once()
        self.assertEqual(purge.call_args.kwargs["folders"], ["done"])
        self.assertFalse(purge.call_args.kwargs["dry_run"])
        self.assertEqual(emitted, {"done": 0, "qwen-responses": 3})

    def test_purge_dry_run_reaches_both_purges(self):
        emitted, purge, prune = self._run_purge(
            older_than="7d", folders="done,qwen-responses", dry_run=True
        )

        prune.assert_called_once_with(7 * 86400, dry_run=True)
        purge.assert_called_once()
        self.assertTrue(purge.call_args.kwargs["dry_run"])
        self.assertEqual(emitted, {"done": 0, "qwen-responses": 3})

    def test_purge_default_folders_never_touch_qwen_responses(self):
        emitted, purge, prune = self._run_purge(older_than="30d")

        prune.assert_not_called()
        purge.assert_called_once()
        self.assertEqual(emitted, {"done": 0, "error": 0})

    def test_purge_qwen_responses_refused_dir_is_cli_error(self):
        from core.cli_errors import CLIError
        from worker.commands import PurgeCommand

        with (
            patch("worker.queue_maintenance.purge") as purge,
            patch(
                "worker.qwen.responses.prune_responses",
                side_effect=OSError("not a directory owned by this user"),
            ),
            patch("worker.commands.emit_one") as emit,
        ):
            with self.assertRaises(CLIError):
                PurgeCommand.run(argparse.Namespace(older_than="14d", folders="qwen-responses"))

        purge.assert_not_called()
        emit.assert_not_called()

    def test_cli_purge_qwen_responses_end_to_end(self):
        """Through the real CLI parser: the flag reaches prune_responses and
        the queue folders are untouched."""
        from worker.cli import main

        buf = io.StringIO()
        with (
            patch("worker.queue_maintenance.purge") as purge,
            patch("worker.qwen.responses.prune_responses", return_value=2) as prune,
            redirect_stdout(buf),
        ):
            rc = main(["purge", "--folders", "qwen-responses", "--older-than", "14d"])

        self.assertEqual(rc, 0)
        prune.assert_called_once_with(14 * 86400, dry_run=False)
        purge.assert_not_called()
        self.assertEqual(json.loads(buf.getvalue()), {"qwen-responses": 2})

    def test_cli_purge_dry_run_flag_end_to_end(self):
        from worker.cli import main

        buf = io.StringIO()
        with (
            patch("worker.queue_maintenance.purge") as purge,
            patch("worker.qwen.responses.prune_responses", return_value=4) as prune,
            redirect_stdout(buf),
        ):
            rc = main(["purge", "--folders", "qwen-responses", "--older-than", "14d", "--dry-run"])

        self.assertEqual(rc, 0)
        prune.assert_called_once_with(14 * 86400, dry_run=True)
        purge.assert_not_called()
        self.assertEqual(json.loads(buf.getvalue()), {"qwen-responses": 4})


# ---------------------------------------------------------------------------
# _join_with_timeout
# ---------------------------------------------------------------------------


class TestJoinWithTimeout(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_join_threads_with_zero_timeout(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner

        q.QUEUE_ROOT = self.root

        cfg = WorkerConfig()
        proc = MagicMock(spec=JobProcessor)
        runner = DaemonRunner(cfg, proc)

        done_events = []

        def _work():
            done_events.append(True)

        threads = [threading.Thread(target=_work) for _ in range(3)]
        timeouts = [0, 0, 0]  # zero means join indefinitely

        for t in threads:
            t.start()

        runner._join_with_timeout(threads, timeouts)
        self.assertEqual(len(done_events), 3)

    def test_join_threads_with_positive_timeout(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner

        q.QUEUE_ROOT = self.root

        cfg = WorkerConfig()
        proc = MagicMock(spec=JobProcessor)
        runner = DaemonRunner(cfg, proc)

        def _fast():
            # intentionally empty: thread completes immediately to test join timeout
            pass

        threads = [threading.Thread(target=_fast)]
        for t in threads:
            t.start()

        # Should complete quickly with 10s timeout
        runner._join_with_timeout(threads, [10])
        self.assertFalse(threads[0].is_alive())

    def _runner(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor, WorkerConfig
        from worker.job_runtime import DaemonRunner

        q.QUEUE_ROOT = self.root
        return DaemonRunner(WorkerConfig(), MagicMock(spec=JobProcessor))

    def test_join_budget_is_shared_and_clamped_at_zero(self):
        runner = self._runner()
        first = MagicMock(spec=threading.Thread)
        second = MagicMock(spec=threading.Thread)
        # start=100; first sees elapsed 2 (remaining 3); second sees elapsed 9
        # (budget 4 already spent -> remaining clamped to 0.0, not -5.0).
        with patch("worker.job_runtime.time.time", side_effect=[100.0, 102.0, 109.0]):
            runner._join_with_timeout([first, second], [5, 4])
        first.join.assert_called_once_with(timeout=3.0)
        second.join.assert_called_once_with(timeout=0.0)

    def test_join_non_positive_timeout_thread_is_joined_unbounded(self):
        runner = self._runner()
        unbounded = MagicMock(spec=threading.Thread)
        bounded = MagicMock(spec=threading.Thread)
        with patch("worker.job_runtime.time.time", side_effect=[100.0, 101.0]):
            runner._join_with_timeout([unbounded, bounded], [0, 5])
        unbounded.join.assert_called_once_with()
        bounded.join.assert_called_once_with(timeout=4.0)
