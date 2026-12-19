"""Worker daemon runtime: the DaemonRunner loop.

Job processing lives in ``worker.job_processing`` and the loop's helpers
(claim release, startup recovery, stop signals) in ``worker.daemon_support``.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from core.paths import repo_root
from worker import daemon_support as ds
from worker import queue_maintenance as qm
from worker import queue_ops as q
from worker import queue_transitions as qt
from worker.daemon_support import _THREAD_DIED_REASON, _THREAD_START_FAILED_REASON
from worker.job_processing import JobProcessor, WorkerConfig

logger = logging.getLogger(__name__)

# ============================================================================
# Daemon Runner
# ============================================================================


class DaemonRunner:
    """Runs the worker daemon loop.

    ``tick()`` is the non-blocking, DAEMON-mode tick: it starts threads for
    newly claimed jobs and returns immediately without waiting for them to
    finish, so one long-running job never blocks a later tick from claiming
    other work. Live threads are tracked in ``_live_threads`` (keyed by job
    stem) across ticks and pruned as they finish; an entry exists only for a
    job this runner claimed itself. ``run_once()`` uses a
    separate, still-blocking path (``_run_once_batch``) because
    ``worker run-once``, the workflow ``worker_queue`` dispatch stage, and
    existing tests depend on it waiting for the batch to complete before
    returning.
    """

    def __init__(self, config: WorkerConfig, processor: JobProcessor):
        """Initialize daemon with configuration and processor."""
        self.config = config
        self.processor = processor
        # Maps job stem → (thread, claim_token).  The claim_token is stored
        # alongside the thread so that drain_live_threads and _abandon_claim can
        # verify ownership before requeueing, avoiding the race where another
        # worker claimed the same stem after our thread finished or was requeued.
        self._live_threads: dict[str, tuple[threading.Thread, str | None]] = {}
        self._registry_lock = threading.Lock()
        self.stop_event = threading.Event()

    def tick(self) -> int:
        """Start newly claimed jobs without blocking; return count started.

        Never joins the threads it starts. Each job is claimed in this
        thread before its worker thread starts (see ``_start_batch``).
        Capacity counts live threads alongside the on-disk processing/
        jobs, so a finished-but-unpruned thread still holds its slot. The
        stale-job reap skips every job a live local thread still owns, so a
        slow local job is never requeued and run twice.
        """
        self._prune_live_threads()
        self._recover_staged()
        with self._registry_lock:
            owned = set(self._live_threads)
        ds._reap_stale_unowned(self.config.job_timeout, q.QUEUE_ROOT, owned)

        allowed = self._calculate_allowed_jobs()
        if allowed <= 0:
            return 0

        items = ds._claimable(q.list_pending(), set(self._live_threads))[:allowed]
        if not items:
            return 0

        return self._start_batch(items)

    def _prune_live_threads(self) -> None:
        """Requeue any unfinished processing/ records for dead threads, then drop them.

        After ``_run_guarded`` catches an exception from ``process_claimed``,
        the thread can exit while ``processing/<stem>.json`` remains on disk.
        Without this requeue step, the next tick would silently drop the registry
        entry and leave the job stranded in processing/ — ``drain_live_threads``
        can no longer see it (the stem is gone from the registry), and with
        ``job_timeout=0`` the stale-job reaper also skips it.

        ``requeue_processing`` is a no-op when the processing/ record is already
        gone (normal completion moved it), so calling it unconditionally on every
        dead entry is safe and never recreates a job that finished cleanly.

        The token is passed through as ``claim_token`` to verify ownership under
        the transition lock before staging the record, matching the same pattern
        ``drain_live_threads`` uses.

        A queue I/O or transition-lock error from ``requeue_processing`` is
        caught per stem and logged rather than left to propagate out of
        ``tick()`` and terminate ``run_daemon``: unlike a normal completion,
        a failed requeue attempt is worth retrying, so the registry entry is
        kept (not popped) on failure and this stem is tried again on a later
        tick.
        """
        with self._registry_lock:
            dead_stems = [
                (s, tok) for s, (t, tok) in self._live_threads.items() if not t.is_alive()
            ]
        for stem, token in dead_stems:
            try:
                qt.requeue_processing(
                    stem,
                    reason=_THREAD_DIED_REASON,
                    root=q.QUEUE_ROOT,
                    claim_token=token,
                )
            except Exception:  # nosec B112 - retry this stem on a later tick; logged
                logger.exception(
                    "could not requeue dead thread's job %s (retrying next tick)",
                    stem,
                )
                continue
            with self._registry_lock:
                self._live_threads.pop(stem, None)

    @staticmethod
    def _recover_staged() -> None:
        """Publish staged requeues a failed transition left in processing/.

        A requeue or retry that raises after staging (a publish or rewrite
        failure) leaves a ``*.json.requeue`` file no listing matches, and a
        retry of the same stem then finds its processing/ record gone. Running
        the startup recovery every tick publishes it within one interval
        instead of at the next process start. It takes the transition lock,
        so it never touches a staged file a live transition is still writing.
        """
        try:
            qt.recover_staged_requeues(root=q.QUEUE_ROOT)
        except Exception:  # nosec B110 - retried next tick; logged
            logger.exception("could not recover staged requeues (retrying next tick)")

    @staticmethod
    def _run_guarded(stem: str, target: Callable[[], int]) -> int:
        """Run a job thread's body, logging any exception it lets escape.

        An error raised outside SafeProcessor (bad job metadata, queue I/O)
        must never surface as an uncaught thread exception.
        """
        try:
            return target()
        except Exception:  # nosec B110 - thread boundary; logged, counted as processed
            logger.exception("worker job %s raised outside the handler", stem)
            return 1

    def _process_one_guarded(self, job_path: Path, job_data: dict[str, object]) -> int:
        """run_once thread target: claim and process one pending job."""
        return self._run_guarded(
            job_path.stem, lambda: self.processor.process_one(job_path, job_data)
        )

    def _process_claimed_guarded(
        self, proc_path: Path, job_data: dict[str, object], claim_token: str | None
    ) -> None:
        """Daemon-tick thread target: process a job ``_start_batch`` already claimed."""

        def _body() -> int:
            self.processor.process_claimed(proc_path, job_data, claim_token=claim_token)
            return 1

        self._run_guarded(proc_path.stem, _body)

    @staticmethod
    def _claim(job_path: Path) -> tuple[Path, str] | None:
        """Claim a pending job for this runner; None if it cannot be claimed.

        None covers both another worker winning the claim and a claim that
        raised (logged), so one bad file never stops the daemon loop.

        Returns the (path, token) tuple from ``start_processing`` so the
        caller never needs a second file-read to learn its token: reading the
        file again after ``start_processing`` releases the transition lock has
        a TOCTOU window where a stale-job reaper on another worker could
        reclaim the stem and write a new token.
        """
        try:
            return qt.start_processing(job_path)
        except Exception:  # nosec B110 - skip this job; logged, the loop continues
            logger.exception("worker could not claim job %s", job_path.stem)
            return None

    def _start_batch(self, items: list[tuple[Path, dict[str, object]]]) -> int:
        """Claim each item, then start and register a thread per confirmed claim.

        The claim runs here, in the dispatching thread, before any thread is
        registered. ``_live_threads`` therefore only ever holds jobs this
        runner has moved into processing/ itself, which is what lets
        ``drain_live_threads`` requeue its entries without touching a job
        another worker claimed. Nothing is claimed once a stop is requested.

        A missing claim token means ``start_processing``'s metadata write
        failed; the claim is treated as lost and requeued so the job is not
        run without ownership tracking.

        If a thread fails to start, its registry entry is removed and its
        claim is requeued (no attempt consumed), and no further job is
        claimed this tick: the failure is usually resource exhaustion.
        """
        started = 0
        for p, d in items:
            if self.stop_event.is_set():
                break
            claim = self._claim(p)
            if claim is None:
                continue
            proc_path, token = claim
            if not token:
                # Metadata write inside start_processing failed; we cannot
                # track ownership for this claim.  Requeue it and stop — the
                # missing token means the record is in an undefined state.
                #
                # claim_token=None (explicit) verifies under the transition
                # lock that the record still carries no token before staging
                # it, rather than requeuing this stem unconditionally: a
                # stale-job reaper on another worker could already have
                # reclaimed it with a real token between the metadata failure
                # and this call.
                logger.warning(
                    "worker claim token missing for job %s after start_processing; requeueing",
                    p.stem,
                )
                if not ds._release_unrun_claim(p.stem, None, _THREAD_START_FAILED_REASON):
                    # Track the claim with a never-started placeholder so
                    # _prune_live_threads retries the requeue every tick.
                    self._register_unrun(p.stem, None)
                break
            t = threading.Thread(
                target=self._process_claimed_guarded,
                args=(proc_path, d, token),
                daemon=True,
            )
            with self._registry_lock:
                self._live_threads[p.stem] = (t, token)
            try:
                t.start()
            except Exception:  # nosec B110 - requeue the claim; logged, the loop continues next tick
                self._abandon_claim(p.stem, token)
                break
            started += 1
        return started

    def _abandon_claim(self, stem: str, token: str | None) -> None:
        """Undo a claim whose worker thread never started: unregister and requeue it.

        ``token`` was captured at claim time and is passed through to
        ``requeue_processing`` as ``claim_token``, which revalidates it under
        the transition lock (see ``_stage_and_requeue``'s ``expected_token``).
        A pre-lock read-then-compare here would leave the same window this
        check exists to close: another worker's stale-job reaper can move the
        just-claimed record and re-claim it between our read and the requeue,
        so the comparison must happen atomically under the lock the requeue
        itself takes, not before it.

        The registry entry is dropped only once the requeue call returns. If
        it raises, the never-started thread stays registered, so
        ``_prune_live_threads`` retries the requeue on the next tick, and a
        recovery marker covers a process that dies first (see
        ``_release_unrun_claim``).
        """
        logger.exception("worker thread for job %s failed to start; requeueing", stem)
        if not ds._release_unrun_claim(stem, token, _THREAD_START_FAILED_REASON):
            return
        with self._registry_lock:
            self._live_threads.pop(stem, None)

    def _register_unrun(self, stem: str, token: str | None) -> None:
        """Track a claim no thread will run so ``_prune_live_threads`` retries its requeue.

        The placeholder thread is never started, so it reports ``is_alive()``
        False and the prune treats it like a thread that already exited.
        """
        placeholder = threading.Thread(target=lambda: None, daemon=True)
        with self._registry_lock:
            self._live_threads[stem] = (placeholder, token)

    def _calculate_allowed_jobs(self) -> int:
        """Calculate how many jobs can be started based on max_inflight cap.

        In-flight is the union, by job stem, of one processing/ listing
        (ours or another worker's, e.g. a concurrent ``worker run-once``)
        and the live local threads. A single read means no interleaving can
        drop a job: a live thread counts until it is pruned whether its file
        is still in processing/ or already gone, and each
        external processing/ job counts once. A finished-but-unpruned thread
        over-counts by at most one tick, which is the conservative
        direction. When max_inflight is unbounded (<= 0), live threads are
        still capped at max_per_tick to preserve today's effective
        concurrency rather than spawning unboundedly.
        """
        with self._registry_lock:
            live_stems = set(self._live_threads.keys())
        live = len(live_stems)
        if self.config.max_inflight <= 0:
            return max(0, self.config.max_per_tick - live)
        try:
            in_flight = len(ds._processing_stems(q.QUEUE_ROOT) | live_stems)
        except Exception:  # nosec B110 - unreadable queue; fall back to live threads only
            in_flight = live
        return max(
            0,
            min(self.config.max_per_tick, self.config.max_inflight - in_flight),
        )

    def _run_once_batch(self) -> int:
        """Process one batch of jobs, blocking until every job finishes.

        Uses ``_calculate_allowed_jobs`` for the capacity check; the
        live-thread registry it also accounts for is unpopulated here since
        this path never starts a registered thread, so it degrades to a
        plain processing/-count check.
        """
        qm.reap_stale_processing_jobs(self.config.job_timeout, root=q.QUEUE_ROOT)

        allowed = self._calculate_allowed_jobs()
        if allowed <= 0:
            return 0

        items = ds._claimable(q.list_pending(), set())[:allowed]
        if not items:
            return 0

        return self._process_batch(items)

    def _process_batch(self, items: list[tuple[Path, dict[str, object]]]) -> int:
        """Process a batch of jobs in parallel with threading."""
        threads: list[threading.Thread] = []
        results: list[int] = [0] * len(items)

        timeouts: list[int] = [
            qm.effective_job_timeout(d, self.config.job_timeout) for _, d in items
        ]

        def _run(idx: int, pth: Path, dat: dict[str, object]) -> None:
            results[idx] = self._process_one_guarded(pth, dat)

        for i, (p, d) in enumerate(items):
            t = threading.Thread(target=_run, args=(i, p, d), daemon=True)
            try:
                t.start()
            except Exception:  # nosec B110 - unclaimed job stays pending; join what started
                # Each thread claims its own job, so an unstarted one claimed
                # nothing. Stop here and still join the started ones: raising
                # would let the process exit with their jobs half-run.
                logger.exception("worker thread for job %s failed to start", p.stem)
                timeouts = timeouts[: len(threads)]
                break
            threads.append(t)

        if any(t > 0 for t in timeouts):
            self._join_with_timeout(threads, timeouts)
        else:
            for t in threads:
                t.join()

        return sum(int(x or 0) for x in results)

    def _join_with_timeout(self, threads: list[threading.Thread], timeouts: list[int]) -> None:
        """Join threads using per-job timeouts."""
        start_time = time.time()
        for t, job_timeout in zip(threads, timeouts, strict=True):
            if job_timeout <= 0:
                t.join()
                continue
            elapsed = time.time() - start_time
            remaining = max(0.0, job_timeout - elapsed)
            t.join(timeout=remaining)

    def run_once(self) -> int:
        """Run one batch, blocking until it finishes, and exit.

        Deliberately does not call ``tick()``: ``worker run-once``, the
        workflow ``worker_queue`` dispatch stage, and existing tests depend
        on this call waiting for every started job to finish before
        returning, which the non-blocking ``tick()`` no longer does.
        Like ``run_daemon`` it first publishes any staged requeue a killed
        worker left behind, which no queue listing would otherwise see.
        """
        ds._recover_at_start()
        self._run_once_batch()
        return 0

    def drain_live_threads(self, grace: float) -> list[str]:
        """Wait up to ``grace`` seconds for live job threads; requeue the rest.

        One deadline covers every thread, so the wait for running jobs never
        exceeds ``grace``, and each requeue's lock acquisition is bounded by
        what remains of it. Filesystem I/O is not bounded: a requeue that
        stalls in the filesystem can run past ``grace`` (see
        ``_drain_one_stem``), and the marker written before each attempt
        makes a job interrupted there recoverable at the next start.
        After the deadline every registered claim is probed,
        whatever its thread's state: a thread that died outside the handler
        guard can leave its record behind, and ``requeue_processing`` is a
        no-op once a normal completion has moved the record. A record still in
        processing/ under this runner's token is moved back to pending/ without
        consuming an attempt, with ``last_error`` set to
        ``qt.SHUTDOWN_REQUEUE_REASON``; one whose requeue cannot finish before
        the deadline keeps a marker for startup recovery. Only jobs owned by
        this runner's live threads are touched: ``_start_batch`` registers a
        thread only after this runner's own claim succeeded, so a job another
        worker won is never in the registry and its processing/ file is left
        alone. A job that already left processing/ (it finished during the
        race) is not recreated. A registered thread that never started is
        requeued too. Returns the requeued job stems.

        Delivery is at-least-once. Threads cannot be killed, so a requeued
        job's thread keeps running until the interpreter exits, and the job
        runs again on the next start after a partial first run. If that
        thread finishes first, its outcome transition finds the job gone (or
        claimed again under a new token) and writes nothing, so the requeued
        copy is never overwritten and no done/ or error/ record appears.
        """
        deadline = time.monotonic() + max(0.0, grace)
        with self._registry_lock:
            live = dict(self._live_threads)
        for thread, _tok in live.values():
            if thread.ident is not None:  # join() raises on a never-started thread
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        requeued: list[str] = []
        for stem, (_thread, token) in live.items():
            # Probe every registered entry regardless of alive state: a thread
            # whose _run_guarded caught an exception outside process_claimed can
            # exit while its processing/<id>.json remains, so skipping dead
            # threads (the old `if thread.ident is not None and not
            # thread.is_alive(): continue`) would strand those jobs.
            # requeue_processing is a no-op when the record is already gone
            # (normal completion moved it), so probing a finished thread is
            # safe — it never recreates a job that legitimately completed.
            if self._drain_one_stem(stem, token, deadline):
                requeued.append(stem)
        return requeued

    def _drain_one_stem(self, stem: str, token: str | None, deadline: float) -> bool:
        """Requeue one live-thread's job on shutdown; return True if requeued.

        Split out of ``drain_live_threads`` to keep that loop's cognitive
        complexity in check.

        The token is passed through as claim_token rather than compared here
        first: a pre-check-then-requeue has the same window this check exists
        to close (another worker's reaper can reclaim the stem between the
        check and the requeue), so the comparison must happen atomically
        under requeue_processing's transition lock.

        The remaining time budget, measured after the marker write, is passed
        as lock_timeout, floored at 0.0 (one non-blocking attempt once the
        deadline has passed), so a contended lock never extends the drain.
        The transition lock is the only lock the drain takes on a stem. A
        lock-timeout or I/O failure for one stem is logged and the drain
        continues; its marker stays for startup recovery.

        lock_timeout bounds only acquiring the lock, not the filesystem work
        requeue_processing does while holding it, and a call that starts
        before the deadline can overrun it. Neither can be bounded from pure
        Python short of abandoning a thread mid-syscall, and a stalled
        filesystem would stall the marker write as well. So the shutdown-
        timeout marker is written before every attempt, not only once the
        deadline has passed: whenever the call hangs and launchd SIGKILLs the
        process, recovery intent is already on disk and the next start
        requeues the job. The marker is removed once the call returns
        normally, whatever it returned, and kept if it raises.
        """
        ds._mark_for_recovery(stem, token)
        # Measured after the marker write, not before it: a write that stalls
        # would otherwise leave the lock wait its full pre-write budget and
        # carry the drain past the deadline.
        lock_budget = max(0.0, deadline - time.monotonic())
        try:
            requeue_result = qt.requeue_processing(
                stem,
                reason=qt.SHUTDOWN_REQUEUE_REASON,
                root=q.QUEUE_ROOT,
                claim_token=token,
                lock_timeout=lock_budget,
            )
        except Exception:  # nosec B112 - best-effort shutdown drain; log and continue to remaining jobs
            # A _TransitionLockTimeout means a live job still holds the lock
            # (inside finish()/retry()) past the grace period. Either way the
            # marker stays for recovery at the next start; rewrite it in case
            # the write before the call failed.
            logger.exception(
                "could not requeue job %s on shutdown (skipped); "
                "leaving shutdown-timeout marker for recovery on next start",
                stem,
            )
            ds._mark_for_recovery(stem, token)
            return False
        try:
            ds._remove_shutdown_timeout_marker(stem, token, q.QUEUE_ROOT)
        except Exception:  # nosec B110 - a leftover marker is re-verified by token at next start
            logger.exception("could not remove shutdown-timeout marker for job %s", stem)
        if requeue_result:
            logger.warning("requeued running job %s on shutdown", stem)
            return True
        return False

    def _tick_guarded(self) -> int:
        """Run one ``tick()``; log a failure and report nothing started.

        A queue I/O error escaping one tick (an unreadable pending/ listing, a
        failed reap) must not end the loop: that would skip
        ``drain_live_threads`` and leave every running job's claim in
        processing/. The next tick retries after the idle interval.
        """
        try:
            return self.tick()
        except Exception:  # nosec B110 - logged; the loop retries next interval
            logger.exception("worker tick failed; retrying next interval")
            return 0

    def run_daemon(self) -> int:
        """Run continuous daemon loop until stopped, then drain.

        Calls the non-blocking ``tick()`` each iteration so a long-running
        job never blocks the daemon from claiming other pending work.

        SIGTERM (how launchd stops the agent) and SIGINT both set
        ``stop_event``; handlers are installed only when running in the main
        thread and the previous ones are restored on exit. On stop the loop
        claims no new jobs, then ``drain_live_threads`` waits up to
        ``config.shutdown_grace`` seconds and requeues any job still running
        instead of leaving it in processing/. See
        ``drain_live_threads`` for the at-least-once consequence.
        """
        # Anchor the daemon's cwd to the repo root so job scripts that use
        # relative paths (./bin/...) resolve correctly.
        os.chdir(str(repo_root()))
        # Install stop handlers before staged-requeue recovery so that a
        # SIGTERM/SIGINT arriving while recover_staged_requeues holds
        # _transition_lock still sets stop_event and allows drain_live_threads
        # to run, rather than terminating via the default handler.
        previous = ds._install_stop_handlers(self.stop_event)
        try:
            # Publish any staged requeue a previous crash interrupted
            # (*.json.requeue files invisible to the normal listing), and
            # requeue any job a prior drain could not move before the lock
            # timed out (*.json.shutdown-timeout markers).
            ds._recover_at_start()
            try:
                while not self.stop_event.is_set():
                    n = self._tick_guarded()
                    self.stop_event.wait(self.config.interval if n == 0 else 0.1)
            except KeyboardInterrupt:
                self.stop_event.set()
            logger.info("stopping; waiting up to %ss for running jobs", self.config.shutdown_grace)
            self.drain_live_threads(self.config.shutdown_grace)
        finally:
            ds._restore_signal_handlers(previous)
        logger.info("stopped")
        return 0
