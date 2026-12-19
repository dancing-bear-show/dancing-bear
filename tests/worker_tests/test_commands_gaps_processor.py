"""Tests for worker/commands.py: config, job context, outcome handling, job processor."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.worker_tests.helpers import QueueRootIsolationMixin

# ---------------------------------------------------------------------------
# WorkerConfig
# ---------------------------------------------------------------------------


class TestWorkerConfig(unittest.TestCase):
    def test_defaults(self):
        from worker.job_processing import WorkerConfig

        cfg = WorkerConfig()
        self.assertEqual(cfg.backoff, 60)
        self.assertEqual(cfg.max_per_tick, 3)
        self.assertEqual(cfg.max_inflight, 0)
        self.assertEqual(cfg.job_timeout, 0)
        self.assertEqual(cfg.interval, 5.0)

    def test_custom_values(self):
        from worker.job_processing import WorkerConfig

        cfg = WorkerConfig(backoff=30, max_per_tick=10, max_inflight=5)
        self.assertEqual(cfg.backoff, 30)
        self.assertEqual(cfg.max_per_tick, 10)
        self.assertEqual(cfg.max_inflight, 5)


# ---------------------------------------------------------------------------
# JobContext
# ---------------------------------------------------------------------------


class TestJobContext(unittest.TestCase):
    def test_from_item_parses_job_data(self):
        from worker.job_processing import JobContext

        job_data = {"type": "run_cli", "attempts": 1, "max_attempts": 5}
        ctx = JobContext.from_item(Path("/tmp/x.json"), job_data)  # nosec B108
        self.assertEqual(ctx.job_type, "run_cli")
        self.assertEqual(ctx.attempts, 1)
        self.assertEqual(ctx.max_attempts, 5)

    def test_from_item_defaults_on_missing_fields(self):
        from worker.job_processing import JobContext

        ctx = JobContext.from_item(Path("/tmp/x.json"), {})  # nosec B108
        self.assertEqual(ctx.job_type, "")
        self.assertEqual(ctx.attempts, 0)
        self.assertEqual(ctx.max_attempts, 3)


# ---------------------------------------------------------------------------
# _handle_outcome
# ---------------------------------------------------------------------------


class TestHandleOutcome(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()
        # Import the real (unpatched) functions before any patching occurs
        from worker.queue_transitions import finish as _real_finish
        from worker.queue_transitions import retry as _real_retry

        self._real_finish = _real_finish
        self._real_retry = _real_retry

    def _make_proc_path(self, job_id: str) -> Path:
        from worker import queue_ops as q
        from worker.queue_ops import Job, enqueue
        from worker.queue_transitions import start_processing

        q.QUEUE_ROOT = self.root
        job = Job(id=job_id, type="noop", payload={})
        pending = enqueue(job, root=self.root)
        result = start_processing(pending, self.root)
        assert result is not None  # nosec B101 - narrows Optional for type checker
        proc, _tok = result
        return proc

    def _make_ctx(self, job_id: str, attempts: int = 0, max_attempts: int = 3):
        from worker.job_processing import JobContext

        return JobContext(
            job_path=Path(f"/tmp/{job_id}.json"),  # nosec B108
            job_data={"id": job_id},
            job_type="noop",
            attempts=attempts,
            max_attempts=max_attempts,
        )

    def _make_config(self):
        from worker.job_processing import WorkerConfig

        return WorkerConfig(backoff=0)

    def _make_outcome_ctx(self, proc_path, ctx):
        from worker.job_processing import OutcomeContext

        return OutcomeContext(
            proc_path=proc_path,
            ctx=ctx,
            duration=100,
            command="daemon",
            config=self._make_config(),
        )

    def _patched_finish(self, job_path, success, **kwargs):
        """Call the real finish with the test root."""
        kwargs["root"] = self.root
        return self._real_finish(job_path, success, **kwargs)

    def _patched_retry(self, job_path, **kwargs):
        """Call the real retry with the test root."""
        kwargs["root"] = self.root
        return self._real_retry(job_path, **kwargs)

    def test_success_moves_job_to_done(self):
        from worker.job_processing import _handle_outcome

        proc = self._make_proc_path("h_ok")
        ctx = self._make_ctx("h_ok")
        with (
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
        ):
            _handle_outcome(self._make_outcome_ctx(proc, ctx), True, {"ok": True})
        self.assertTrue((self.root / "done" / "h_ok.json").exists())

    def test_deferred_outcome_moves_job_back_to_pending(self):
        from worker.job_processing import _handle_outcome

        proc = self._make_proc_path("h_defer")
        ctx = self._make_ctx("h_defer")
        with (
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.retry", side_effect=self._patched_retry),
        ):
            _handle_outcome(self._make_outcome_ctx(proc, ctx), False, "deferred-needs-resource")
        self.assertTrue((self.root / "pending" / "h_defer.json").exists())

    def test_terminal_failure_moves_to_error(self):
        from worker.job_processing import _handle_outcome

        proc = self._make_proc_path("h_term")
        ctx = self._make_ctx("h_term")
        with (
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
        ):
            _handle_outcome(self._make_outcome_ctx(proc, ctx), False, "terminal-unrecoverable")
        self.assertTrue((self.root / "error" / "h_term.json").exists())

    def test_retry_exhausted_moves_to_error(self):
        from worker.job_processing import _handle_outcome

        proc = self._make_proc_path("h_exhaust")
        # attempts=2, max_attempts=3: attempts+1=3 >= max_attempts -> error
        ctx = self._make_ctx("h_exhaust", attempts=2, max_attempts=3)
        with (
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
        ):
            _handle_outcome(self._make_outcome_ctx(proc, ctx), False, "some error")
        self.assertTrue((self.root / "error" / "h_exhaust.json").exists())

    def test_retry_not_exhausted_moves_back_to_pending(self):
        from worker.job_processing import _handle_outcome

        proc = self._make_proc_path("h_retry")
        # attempts=0, max_attempts=3: can retry
        ctx = self._make_ctx("h_retry", attempts=0, max_attempts=3)
        with (
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.retry", side_effect=self._patched_retry),
        ):
            _handle_outcome(self._make_outcome_ctx(proc, ctx), False, "transient error")
        self.assertTrue((self.root / "pending" / "h_retry.json").exists())


# ---------------------------------------------------------------------------
# JobProcessor
# ---------------------------------------------------------------------------


class TestJobProcessor(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()
        # Capture real functions before any patching
        from worker.queue_transitions import finish as _real_finish
        from worker.queue_transitions import retry as _real_retry
        from worker.queue_transitions import start_processing as _real_start

        self._real_finish = _real_finish
        self._real_retry = _real_retry
        self._real_start = _real_start

    def _make_config(self, **kwargs):
        from worker.job_processing import WorkerConfig

        return WorkerConfig(**kwargs)

    def _patched_finish(self, job_path, success, **kwargs):
        kwargs["root"] = self.root
        return self._real_finish(job_path, success, **kwargs)

    def _patched_retry(self, job_path, **kwargs):
        kwargs["root"] = self.root
        return self._real_retry(job_path, **kwargs)

    def _patched_start(self, job_path, root=None):
        return self._real_start(job_path, self.root)

    def test_process_one_unknown_handler_moves_to_error(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        job = Job(id="proc_unk", type="unknown_type_xyz", payload={})
        pending = enqueue(job, root=self.root)
        job_data = json.loads(pending.read_text())

        processor = JobProcessor(self._make_config(), "daemon")
        with (
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.start_processing", side_effect=self._patched_start),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
        ):
            result = processor.process_one(pending, job_data)

        self.assertEqual(result, 1)
        self.assertTrue((self.root / "error" / "proc_unk.json").exists())

    def test_process_one_success_moves_to_done(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        job = Job(id="proc_ok", type="workflow_stage", payload={"cli_commands": []})
        pending = enqueue(job, root=self.root)
        job_data = json.loads(pending.read_text())

        processor = JobProcessor(self._make_config(), "daemon")
        with (
            patch(
                "worker.job_processing.HANDLERS", {"workflow_stage": lambda j: (True, {"ok": True})}
            ),
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.start_processing", side_effect=self._patched_start),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
        ):
            result = processor.process_one(pending, job_data)

        self.assertEqual(result, 1)
        self.assertTrue((self.root / "done" / "proc_ok.json").exists())

    def test_process_one_returns_zero_when_already_claimed(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        job = Job(id="proc_claim", type="noop", payload={})
        pending = enqueue(job, root=self.root)
        job_data = json.loads(pending.read_text())

        processor = JobProcessor(self._make_config(), "daemon")
        # Patch start_processing to return None (already claimed)
        with patch("worker.queue_transitions.start_processing", return_value=None):
            result = processor.process_one(pending, job_data)

        self.assertEqual(result, 0)

    def test_process_one_exception_in_handler_causes_retry(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        job = Job(id="proc_exc", type="bang", payload={}, max_attempts=3)
        pending = enqueue(job, root=self.root)
        job_data = json.loads(pending.read_text())

        def _boom(j):
            raise RuntimeError("unexpected error")

        processor = JobProcessor(self._make_config(backoff=0), "daemon")
        with (
            patch("worker.job_processing.HANDLERS", {"bang": _boom}),
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.start_processing", side_effect=self._patched_start),
            patch("worker.queue_transitions.retry", side_effect=self._patched_retry),
        ):
            result = processor.process_one(pending, job_data)

        self.assertEqual(result, 1)
        # Should be in pending (retry) since attempts=0 < max_attempts=3
        self.assertTrue((self.root / "pending" / "proc_exc.json").exists())

    def test_process_one_exception_exhausted_moves_to_error(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        job = Job(id="proc_exc2", type="bang2", payload={}, attempts=2, max_attempts=3)
        pending = enqueue(job, root=self.root)
        job_data = json.loads(pending.read_text())
        job_data["attempts"] = 2  # ensure it's in the data dict

        def _boom(j):
            raise RuntimeError("boom")

        processor = JobProcessor(self._make_config(backoff=0), "daemon")
        with (
            patch("worker.job_processing.HANDLERS", {"bang2": _boom}),
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.start_processing", side_effect=self._patched_start),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
        ):
            result = processor.process_one(pending, job_data)

        self.assertEqual(result, 1)
        self.assertTrue((self.root / "error" / "proc_exc2.json").exists())

    def test_process_one_applies_job_timeout_to_payload(self):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        job = Job(id="proc_to", type="with_timeout", payload={"x": 1})
        pending = enqueue(job, root=self.root)
        job_data = json.loads(pending.read_text())

        captured = {}

        def _handler(j):
            captured["payload"] = j.get("payload", {})
            return True, "ok"

        processor = JobProcessor(self._make_config(job_timeout=30), "daemon")
        with (
            patch("worker.job_processing.HANDLERS", {"with_timeout": _handler}),
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.start_processing", side_effect=self._patched_start),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
        ):
            processor.process_one(pending, job_data)

        self.assertEqual(captured["payload"].get("timeout"), 30)

    def _process_with_payload(self, job_id, payload, **config):
        from worker import queue_ops as q
        from worker.job_processing import JobProcessor
        from worker.queue_ops import Job, _ensure_dirs, enqueue

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)
        pending = enqueue(Job(id=job_id, type="guarded", payload=payload), root=self.root)
        job_data = json.loads(pending.read_text())
        handler = MagicMock(return_value=(True, "ok"))

        processor = JobProcessor(self._make_config(**config), "daemon")
        with (
            patch("worker.job_processing.HANDLERS", {"guarded": handler}),
            patch("worker.job_processing.log_perf_jsonl"),
            patch("worker.queue_transitions.start_processing", side_effect=self._patched_start),
            patch("worker.queue_transitions.finish", side_effect=self._patched_finish),
            patch("worker.queue_transitions.retry", side_effect=self._patched_retry),
        ):
            result = processor.process_one(pending, job_data)
        return result, handler

    def test_process_one_non_object_payload_is_terminal_error(self):
        # dict() on these raised outside the error envelope, stranding the job in processing/.
        # A list of pairs converts to a dict without raising, so it must be rejected by type.
        cases = {"str": "bad", "int": 123, "pairs": [["message", "x"]]}
        for name, payload in cases.items():
            for timeout in (0, 30):
                job_id = f"bad_{name}_{timeout}"
                with self.subTest(payload=payload, job_timeout=timeout):
                    result, handler = self._process_with_payload(
                        job_id, payload, job_timeout=timeout
                    )
                    self.assertEqual(result, 1)
                    handler.assert_not_called()
                    err = self.root / "error" / f"{job_id}.json"
                    self.assertTrue(err.exists())
                    self.assertIn("invalid payload", err.read_text())
                    self.assertFalse((self.root / "processing" / f"{job_id}.json").exists())
                    self.assertFalse((self.root / "pending" / f"{job_id}.json").exists())

    def test_process_one_object_or_missing_payload_reaches_handler_as_object(self):
        cases = (
            ("good_obj", {"x": 1}, 0, {"x": 1}),
            ("good_none", None, 0, {}),
            ("good_none_to", None, 30, {"timeout": 30}),
        )
        for job_id, payload, timeout, expected in cases:
            with self.subTest(payload=payload, job_timeout=timeout):
                result, handler = self._process_with_payload(job_id, payload, job_timeout=timeout)
                self.assertEqual(result, 1)
                handler.assert_called_once()
                self.assertEqual(handler.call_args.args[0]["payload"], expected)
                self.assertTrue((self.root / "done" / f"{job_id}.json").exists())
