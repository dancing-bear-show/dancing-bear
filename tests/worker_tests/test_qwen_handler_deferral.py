"""Tests for worker.qwen.handler: deferral bounds and admission cap."""

from __future__ import annotations

import contextlib
import json
import time
import unittest.mock as mock
from pathlib import Path

from tests.worker_tests.qwen_fixtures import (
    GREET_PATH,
    REAL_LANE_DEPTH,
    QwenHandlerCase,
    http_error,
    require,
)
from tests.worker_tests.qwen_handler_helpers import _PLAIN
from worker import queue_ops as q
from worker import queue_transitions as qt
from worker.qwen import contract as qwen_contract
from worker.qwen import guards as qwen_guards
from worker.qwen import handler as qwen_handler


class QwenDeferralBoundTests(QwenHandlerCase):
    """contract.deferral_bound: count and wall-clock ceilings, plus cleanup."""

    def _lock_unavailable(self) -> contextlib.AbstractContextManager[object]:
        return mock.patch("worker.qwen.modellock._acquire_model_lock", return_value=False)

    def test_deferral_counter_persists_across_a_real_retry_cycle(self) -> None:
        """retry() reloads the job from disk and writes only attempts,
        not_before, updated_at and last_error, so a payload-embedded counter
        is inert. The side-channel file must survive a deferral retry()."""
        queue_root = Path(self.tmpdir) / "queue"
        job = q.Job(
            id="deferral-persist-job",
            type="qwen_patch",
            payload={"files": [GREET_PATH], "instruction": "x"},
        )
        claim = require(qt.start_processing(q.enqueue(job, root=queue_root), root=queue_root))
        proc_path, _tok = claim

        with self._lock_unavailable():
            ok, out = qwen_handler.handle_qwen_patch(self.job(id=job.id))
        qt.retry(proc_path, delay_sec=60, reason=str(out), root=queue_root, count_attempt=False)
        with self._lock_unavailable():
            qwen_handler.handle_qwen_patch(self.job(id=job.id))

        self.assertFalse(ok)
        on_disk = json.loads(
            (queue_root / "pending" / f"{job.id}.json").read_text(encoding="utf-8")
        )
        self.assertEqual(on_disk["attempts"], 0)
        self.assertEqual(on_disk["last_error"], "deferred-qwen-busy")
        counter = json.loads(self.deferral_file(job.id).read_text(encoding="utf-8"))
        self.assertEqual(counter["count"], 2)
        self.assertEqual(counter["reasons"], {"qwen-busy": 2})

    def test_deferral_below_ceiling_stays_deferred(self) -> None:
        ceiling = qwen_contract.THRESHOLDS.deferral_ceiling_count
        self.seed_deferrals(ceiling - 2, "qwen-busy")

        with self._lock_unavailable():
            ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, "deferred-qwen-busy"))
        state = json.loads(self.deferral_file().read_text(encoding="utf-8"))
        self.assertEqual(state["count"], ceiling - 1)

    def test_deferral_limit_reached_at_exact_ceiling_is_terminal(self) -> None:
        self.seed_deferrals(qwen_contract.THRESHOLDS.deferral_ceiling_count - 1, "qwen-busy")

        with self._lock_unavailable():
            ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, "terminal-deferral-limit: qwen-busy"))
        self.assertFalse(
            self.deferral_file().exists(), "side-channel file must be deleted on a terminal exit"
        )

    def test_low_memory_and_low_disk_deferrals_reach_the_limit(self) -> None:
        for reason, seam in (
            ("low-memory", "_available_memory_bytes"),
            ("low-disk", "_free_disk_bytes"),
        ):
            with self.subTest(reason=reason):
                self.seed_deferrals(qwen_contract.THRESHOLDS.deferral_ceiling_count - 1, reason)
                with mock.patch(f"worker.qwen.guards.{seam}", return_value=1024):
                    ok, out = self.run_handler()
                self.assertEqual((ok, out), (False, f"terminal-deferral-limit: {reason}"))
                self.assertFalse(self.deferral_file().exists())

    def test_wallclock_backstop_triggers_limit(self) -> None:
        self.deferral_dir.mkdir(parents=True)
        forty_six_min_ago = time.time() - 46 * 60
        self.deferral_file().write_text(
            json.dumps(
                {"count": 1, "reasons": {"qwen-busy": 1}, "first_deferred_at": forty_six_min_ago}
            ),
            encoding="utf-8",
        )

        with self._lock_unavailable():
            ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, "terminal-deferral-limit: qwen-busy"))
        self.assertFalse(self.deferral_file().exists())

    def test_wallclock_below_backstop_stays_deferred(self) -> None:
        self.deferral_dir.mkdir(parents=True)
        forty_four_min_ago = time.time() - 44 * 60
        self.deferral_file().write_text(
            json.dumps(
                {"count": 1, "reasons": {"qwen-busy": 1}, "first_deferred_at": forty_four_min_ago}
            ),
            encoding="utf-8",
        )

        with self._lock_unavailable():
            self.assertEqual(self.run_handler(), (False, "deferred-qwen-busy"))

    def _cleanup_case(
        self, expected_prefix: str, survives: bool, payload: dict[str, object] | None = None
    ) -> None:
        self.seed_deferrals(3, "qwen-busy")
        ok, out = self.run_handler(payload)
        self.assertTrue(str(out if not ok else "success").startswith(expected_prefix), out)
        self.assertEqual(self.deferral_file().exists(), survives)
        self.deferral_file().unlink(missing_ok=True)

    def test_plain_failure_keeps_deferral_state(self) -> None:
        """A plain failure is retried under the same job id and may defer again."""
        self.generate_error = http_error(503)

        self._cleanup_case(_PLAIN, survives=True)

    def test_every_terminal_exit_clears_deferral_state(self) -> None:
        with self.subTest(outcome="terminal-no-edits-found"):
            self.generate_response = {"response": "no"}
            self._cleanup_case("terminal-no-edits-found", survives=False)
        with self.subTest(outcome="terminal-path-not-allowed"):
            self._cleanup_case(
                "terminal-path-not-allowed", survives=False, payload={"files": ["src/missing.py"]}
            )
        with self.subTest(outcome="terminal-model-not-found"):
            self.generate_error = http_error(404)
            self._cleanup_case("terminal-model-not-found", survives=False)

    def test_success_clears_deferral_state(self) -> None:
        self._cleanup_case("success", survives=False)


class QwenAdmissionCapTests(QwenHandlerCase):
    def test_excess_job_returns_terminal_lane_over_capacity(self) -> None:
        with mock.patch(
            "worker.qwen.guards._lane_depth", return_value=qwen_contract.THRESHOLDS.max_lane_depth
        ):
            ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, "terminal-lane-over-capacity"))
        self.assertEqual(self.generate_requests(), [])

    def test_lane_depth_counts_only_qwen_patch_jobs(self) -> None:
        """Ten pending jobs of another type must not fill the qwen lane."""
        queue_root = Path(self.tmpdir) / "queue"
        for i in range(qwen_contract.THRESHOLDS.max_lane_depth):
            q.enqueue(q.Job(id=f"cli-{i}", type="run_cli", payload={}), root=queue_root)
        q.enqueue(q.Job(id="qwen-a", type="qwen_patch", payload={}), root=queue_root)
        qwen_b = q.enqueue(q.Job(id="qwen-b", type="qwen_patch", payload={}), root=queue_root)
        qt.start_processing(qwen_b, root=queue_root)

        with (
            mock.patch("worker.queue_ops.QUEUE_ROOT", queue_root),
            mock.patch("worker.qwen.guards._lane_depth", wraps=REAL_LANE_DEPTH),
        ):
            self.assertEqual(qwen_guards._lane_depth("qwen_patch"), 2)
            self.assertEqual(
                qwen_guards._lane_depth("run_cli"), qwen_contract.THRESHOLDS.max_lane_depth
            )
            ok, _ = self.run_handler()

        self.assertTrue(ok, "a full run_cli lane must not trip the qwen_patch admission cap")

    def test_deferred_job_with_future_not_before_counts_toward_the_cap(self) -> None:
        """Every deferral sets a future not_before; list_pending hides such jobs,
        so a count built on it would let a deferred backlog grow unbounded."""
        queue_root = Path(self.tmpdir) / "queue"
        q.enqueue(
            q.Job(
                id="qwen-deferred", type="qwen_patch", payload={}, not_before="2999-01-01T00:00:00Z"
            ),
            root=queue_root,
        )
        for i in range(qwen_contract.THRESHOLDS.max_lane_depth - 1):
            q.enqueue(q.Job(id=f"qwen-{i}", type="qwen_patch", payload={}), root=queue_root)

        with (
            mock.patch("worker.queue_ops.QUEUE_ROOT", queue_root),
            mock.patch("worker.qwen.guards._lane_depth", wraps=REAL_LANE_DEPTH),
        ):
            self.assertEqual(
                qwen_guards._lane_depth("qwen_patch"), qwen_contract.THRESHOLDS.max_lane_depth
            )
            ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, "terminal-lane-over-capacity"))
        self.assertEqual(self.generate_requests(), [])
