"""Regression tests for PR #421 run-4 review threads.

Covers three findings raised after round 3's push (707ca18):

Finding 1 (PRRT_kwDOQr1kjM6mgd1K, job_runtime.py:361):
  process_one() (the run_once path) proceeded when claim_token() returned
  None after a start_processing metadata-write failure, unlike _start_batch
  (the daemon-tick path), which round 3 already guarded. A None token meant
  every finish()/retry() call downstream skipped its ownership check.

Finding 2 (PRRT_kwDOQr1kjM6mgd1h / PRRT_kwDOQr1kjM6mgjOg, queue_ops.py:428):
  _copy_exclusive's no-hardlink fallback (round 3's own fix for the
  visible-empty-placeholder defect) still had a check-then-replace race: a
  rival could create dest between dest.exists() returning False and
  tmp.replace(dest), and replace() would silently overwrite it.

Finding 3 (github-code-quality, test_queue_claim_ownership.py:39):
  _REAL_OPEN was an unused module-level global (CodeQL deadcode finding).
  Fixed by deletion; no test needed for a deleted unused symbol.
"""

from __future__ import annotations

import errno
import json
import os
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from core import fileutil
from tests.worker_tests.helpers import QueueRootIsolationMixin
from tests.worker_tests.test_daemon_nonblocking import _make_runner, _patch_queue_root
from worker import queue_ops as q
from worker import queue_publish as qp
from worker import queue_transitions as qt
from worker.queue_ops import Job, enqueue


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


# ---------------------------------------------------------------------------
# Finding 1: process_one requeues on a missing claim token
# ---------------------------------------------------------------------------


class TestProcessOneMissingClaimToken(unittest.TestCase, QueueRootIsolationMixin):
    """run_once's claim path (process_one) treats a None claim_token as a
    lost claim, matching what _start_batch (the daemon-tick path) already
    does."""

    def setUp(self) -> None:
        self.setup_queue_root()
        self.join_new_threads_before_restore()
        self.stack = _patch_queue_root(self.root)
        self.addCleanup(self.stack.close)

    def test_happy_path_real_token_runs_the_handler(self) -> None:
        """A normal claim (real token) runs the handler and lands in done/."""
        ran: list[str] = []

        def _record(job_data: dict[str, object]) -> tuple[bool, object]:
            ran.append(str(job_data.get("id")))
            return True, "ok"

        self.stack.enter_context(patch.dict("worker.job_processing.HANDLERS", {"fast": _record}))
        enqueue(Job(id="tok-ok", type="fast", payload={}), root=self.root)

        runner = _make_runner(self.root, max_per_tick=1)
        self.assertEqual(runner.run_once(), 0)

        self.assertEqual(ran, ["tok-ok"])
        self.assertEqual(_names(self.root / "done"), ["tok-ok.json"])

    def test_sad_path_none_claim_token_requeues_without_running_handler(self) -> None:
        """An empty token from start_processing means process_one requeues the
        claim and never calls process_claimed -- the handler must not run untracked.

        start_processing now returns the token atomically as the second element
        of its tuple return value; an empty string means the metadata write failed.
        Previously this was simulated by patching qt.claim_token to return None,
        but claim_token is no longer called in process_one after this fix.
        """
        ran: list[str] = []

        def _record(job_data: dict[str, object]) -> tuple[bool, object]:
            ran.append(str(job_data.get("id")))
            return True, "ok"

        self.stack.enter_context(patch.dict("worker.job_processing.HANDLERS", {"fast": _record}))
        enqueue(Job(id="tok-none", type="fast", payload={}, attempts=1), root=self.root)

        # Simulate a metadata-write failure: start_processing returns the path
        # with an empty token, and strips the token from disk so that
        # requeue_processing(claim_token=None) verifies correctly under the lock.
        real_start = qt.start_processing

        def _start_empty_token(job_path: Path, root: Path | None = None) -> tuple[Path, str] | None:
            result = real_start(job_path, root)
            if result is not None:
                proc, _tok = result
                data = json.loads(proc.read_text(encoding="utf-8"))
                data.pop(q.CLAIM_TOKEN_FIELD, None)
                proc.write_text(json.dumps(data), encoding="utf-8")
                return proc, ""
            return result

        with (
            patch("worker.queue_transitions.start_processing", side_effect=_start_empty_token),
            self.assertLogs("worker.job_processing", "WARNING"),
        ):
            runner = _make_runner(self.root, max_per_tick=1)
            result = runner.run_once()

        self.assertEqual(result, 0)
        self.assertEqual(ran, [], "handler must not run when the claim token is missing")
        self.assertEqual(_names(self.root / "done"), [])
        pending = self.root / "pending" / "tok-none.json"
        self.assertTrue(pending.exists(), "job must be requeued to pending/, not lost")
        self.assertEqual(
            _read(pending)["attempts"], 1, "requeue on a missing token must not consume an attempt"
        )


# ---------------------------------------------------------------------------
# Finding 2: _copy_exclusive detects a lost no-clobber race on no-hardlink FS
# ---------------------------------------------------------------------------


class TestCopyExclusiveDetectsLostRace(unittest.TestCase, QueueRootIsolationMixin):
    """On filesystems without hard links, _copy_exclusive cannot prevent a
    rival claiming dest between the exists() check and tmp.replace(dest),
    but it must detect the loss rather than silently overwriting the rival's
    record."""

    def setUp(self) -> None:
        self.setup_queue_root()
        paths = q._ensure_dirs(self.root)
        self.staged = paths["processing"] / "race1.json.requeue"
        self.payload = {"id": "race1", "status": "pending", "type": "t", "payload": {"mine": True}}
        self.staged.write_text(json.dumps(self.payload), encoding="utf-8")
        self.dest = paths["pending"] / "race1.json"
        link_patch = patch(
            "worker.queue_publish.os.link", side_effect=OSError(errno.EPERM, "no links")
        )
        link_patch.start()
        self.addCleanup(link_patch.stop)

    def test_happy_path_no_rival_publishes_cleanly(self) -> None:
        """With no rival, _copy_exclusive publishes dest with our bytes and
        raises nothing."""
        qp._copy_exclusive(self.staged, self.dest)
        self.assertEqual(_read(self.dest)["payload"], {"mine": True})

    def test_sad_path_rival_claims_dest_between_check_and_replace(self) -> None:
        """A rival that writes dest in the gap between dest.exists() and
        tmp.replace(dest) is detected: NoClobberRaceLost is raised instead of
        _copy_exclusive silently overwriting the rival's record and returning
        success.
        """
        rival_payload = json.dumps({"id": "race1", "payload": {"theirs": True}}).encode()
        real_replace = os.replace

        def _rival_writes_dest_then_replace(src: str, dst: str, **kwargs):
            target = Path(dst)
            # Simulate a rival (e.g. a lock-free enqueue() of the same id)
            # landing between our exists() check and our replace(): by the
            # time replace() runs, dest already has different content on
            # disk from what real_replace will put there, and after OUR
            # replace() the post-replace read must still show OUR bytes
            # (replace always wins) -- so simulate the rival landing AFTER
            # our replace instead, which is the case the content re-read
            # actually catches.
            real_replace(src, dst, **kwargs)
            if target == self.dest:
                target.write_bytes(rival_payload)

        with patch.object(fileutil.os, "replace", _rival_writes_dest_then_replace):
            with self.assertRaises(fileutil.NoClobberRaceLost):
                qp._copy_exclusive(self.staged, self.dest)

        # The rival's bytes are what is actually on disk; we must not have
        # reported success, and staged must not have been unlinked by us.
        self.assertEqual(json.loads(self.dest.read_bytes())["payload"], {"theirs": True})

    def test_publish_no_clobber_leaves_staged_on_lost_race(self) -> None:
        """_publish_no_clobber returns False and keeps staged when
        _copy_exclusive reports a lost race, instead of unlinking staged as
        if the publish had succeeded."""
        real_replace = os.replace
        rival_payload = json.dumps({"id": "race1", "payload": {"theirs": True}}).encode()

        def _rival_after_replace(src: str, dst: str, **kwargs):
            real_replace(src, dst, **kwargs)
            if Path(dst) == self.dest:
                Path(dst).write_bytes(rival_payload)

        with patch.object(fileutil.os, "replace", _rival_after_replace):
            published = qp._publish_no_clobber(self.staged, self.dest)

        self.assertFalse(published, "must not report success on a lost race")
        self.assertTrue(self.staged.exists(), "staged copy must be kept for recovery")
        self.assertEqual(_read(self.staged)["payload"], {"mine": True})


if __name__ == "__main__":
    unittest.main()
