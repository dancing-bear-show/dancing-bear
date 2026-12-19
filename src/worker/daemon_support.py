"""Helpers for the worker daemon loop.

Releasing claims a worker will not run, startup recovery, capacity probes of
processing/, the stale-job reap that skips locally owned jobs, and stop-signal
handling.
"""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Callable
from pathlib import Path
from types import FrameType

from core.date_utils import now_utc
from worker import queue_maintenance as qm
from worker import queue_ops as q
from worker import queue_shutdown as qs
from worker import queue_transitions as qt

logger = logging.getLogger(__name__)

# Shared with worker.job_runtime and worker.job_processing (and their tests).
__all__ = [
    "_THREAD_DIED_REASON",
    "_THREAD_START_FAILED_REASON",
    "_claimable",
    "_install_stop_handlers",
    "_make_stop_handler",
    "_mark_for_recovery",
    "_processing_stems",
    "_reap_stale_unowned",
    "_recover_at_start",
    "_release_unrun_claim",
    "_remove_shutdown_timeout_marker",
    "_restore_signal_handlers",
    "_write_shutdown_timeout_marker",
]

# Signals that ask the daemon to stop. launchd stops an agent with SIGTERM,
# so treating SIGTERM like Ctrl-C is what lets the drain run under launchd.
_STOP_SIGNALS: tuple[signal.Signals, ...] = (signal.SIGTERM, signal.SIGINT)

_SignalHandler = Callable[[int, FrameType | None], object] | int | None

# last_error for a claimed job requeued because its worker thread never started.
_THREAD_START_FAILED_REASON = "requeued-thread-start-failed"
# last_error for a claimed job requeued because its thread died with an unhandled
# exception (outside the SafeProcessor guard) and left a processing/ record behind.
_THREAD_DIED_REASON = "requeued-thread-died-unhandled"


def _write_shutdown_timeout_marker(job_id: str, claim_token: str | None, root: Path) -> None:
    """Delegate to queue_shutdown to write a shutdown-timeout sentinel for ``job_id``.

    ``claim_token`` is the token this runner observed for the stem before the
    lock timed out; it is encoded into the marker so recovery can verify
    ownership atomically instead of requeueing by stem alone.
    """
    qs.write_shutdown_timeout_marker(job_id, claim_token, root)


def _remove_shutdown_timeout_marker(job_id: str, claim_token: str | None, root: Path) -> None:
    """Delegate to queue_shutdown to remove a shutdown-timeout marker for ``job_id``.

    Called when a post-deadline requeue that raced ahead of its own
    precautionary marker write succeeds after all, so the marker's recovery
    intent is no longer needed.
    """
    qs.remove_shutdown_timeout_marker(job_id, claim_token, root)


def _mark_for_recovery(stem: str, token: str | None) -> None:
    """Write the shutdown-timeout marker for ``stem``; log on failure.

    The marker is the queue's durable requeue intent: the next worker start
    (``recover_shutdown_timeout_markers``) requeues the processing/ record if
    ``token`` still matches it. The marker encodes ``token`` so recovery
    revalidates ownership under the transition lock instead of requeueing by
    stem alone.
    """
    try:
        _write_shutdown_timeout_marker(stem, token, q.QUEUE_ROOT)
    except Exception:  # nosec B110 - logged; the job may stay in processing/ if the process dies now
        logger.exception(
            "could not write shutdown-timeout marker for job %s; "
            "job may remain stranded in processing/ if shutdown does not complete",
            stem,
        )


def _release_unrun_claim(stem: str, token: str | None, reason: str) -> bool:
    """Requeue a claim this worker will not run; return False if the requeue raised.

    One policy for every site that gives a claim up without running it (a
    tokenless claim in ``process_one`` and ``_start_batch``, a thread that
    never started in ``_abandon_claim``): one requeue attempt, and when it
    raises, an error log naming the stem plus a recovery marker, so the
    processing/ record is never left with nothing tracking it. The next
    worker start requeues it from the marker; the daemon sites also keep a
    registry entry so ``_prune_live_threads`` retries every tick. No thread
    ever ran these claims, so the marker names no drain owner and any
    worker's recovery may consume it. A marker left after a later successful
    retry is stale and is discarded at the next start once the record is
    gone or carries a different token.

    ``token`` is passed through as ``claim_token`` (an explicit ``None`` for a
    tokenless claim), so the requeue revalidates ownership under the
    transition lock rather than moving a stem someone else has since claimed.
    """
    try:
        result = qt.requeue_processing(stem, reason=reason, root=q.QUEUE_ROOT, claim_token=token)
    except Exception:  # nosec B110 - logged; a recovery marker keeps the claim tracked
        logger.exception(
            "could not requeue unrun claim for job %s; leaving a recovery marker "
            "for the next worker start",
            stem,
        )
        _mark_for_recovery(stem, token)
        return False
    if result is None:
        logger.warning("unrun claim for job %s not requeued (already gone or reclaimed)", stem)
    return True


def _recover_at_start() -> None:
    """Run both startup recoveries, each isolated so one failure skips neither.

    Staged requeues (``*.json.requeue``) and shutdown-timeout markers are
    independent: an error from one must not stop the other or abort the
    caller's startup. Anything not recovered stays on disk; the daemon tick
    retries staged requeues every interval, and markers are retried at the
    next start.
    """
    recoveries: tuple[tuple[str, Callable[..., list[str]]], ...] = (
        ("staged requeues", qt.recover_staged_requeues),
        ("shutdown-timeout markers", qs.recover_shutdown_timeout_markers),
    )
    for label, recover in recoveries:
        try:
            recover(root=q.QUEUE_ROOT)
        except Exception:  # nosec B110 - logged; left on disk for a later pass
            logger.exception("could not recover %s at startup", label)


def _processing_stems(root: Path) -> set[str]:
    """Return the job stems currently in processing/ under ``root``."""
    folder = q._ensure_dirs(root)["processing"]
    return {p.stem for p in q._list_job_paths(folder)}


def _claimable(
    pending: list[tuple[Path, dict[str, object]]], skip: set[str]
) -> list[tuple[Path, dict[str, object]]]:
    """Drop pending jobs in ``skip`` or whose id is already in processing/.

    ``start_processing`` refuses such a duplicate, so selecting it would spend
    a slot of the ``allowed`` slice on a claim that cannot succeed -- every
    tick, while the original runs. The claim itself re-checks under the lock.
    """
    busy = skip | _processing_stems(q.QUEUE_ROOT)
    return [(p, d) for p, d in pending if p.stem not in busy]


def _reap_stale_unowned(job_timeout: int, root: Path, owned: set[str]) -> list[str]:
    """Reap stale processing/ jobs under ``root``, skipping stems in ``owned``.

    Mirrors ``qm.reap_stale_processing_jobs`` but never touches a job a live
    local thread is still executing: moving it back to pending/ would let a
    later tick run it a second time while the original is still running.
    """
    paths = q._ensure_dirs(root)
    now = now_utc()
    log = logging.getLogger(qm.__name__)
    reaped: list[str] = []
    for p in q._list_job_paths(paths["processing"]):
        if p.stem in owned:
            continue
        job_id = qm._reap_one_job(p, job_timeout, paths, now, log)
        if job_id:
            reaped.append(job_id)
    return reaped


def _make_stop_handler(stop: threading.Event) -> Callable[[int, FrameType | None], None]:
    """Return a signal handler that only sets ``stop``.

    Kept to one Event.set so it is safe to run between any two bytecodes of
    the main thread; the daemon loop does the actual shutdown work.
    """

    def _handler(signum: int, _frame: FrameType | None) -> None:
        stop.set()

    return _handler


def _install_stop_handlers(stop: threading.Event) -> dict[signal.Signals, _SignalHandler]:
    """Route SIGTERM and SIGINT to ``stop``; return the handlers they replace.

    Python only allows signal handlers to be installed from the main thread,
    so a daemon run from any other thread installs nothing and stops via the
    Event alone.
    """
    if threading.current_thread() is not threading.main_thread():
        return {}
    handler = _make_stop_handler(stop)
    previous: dict[signal.Signals, _SignalHandler] = {}
    for sig in _STOP_SIGNALS:
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, handler)
    return previous


def _restore_signal_handlers(previous: dict[signal.Signals, _SignalHandler]) -> None:
    """Reinstate handlers captured by ``_install_stop_handlers``."""
    for sig, handler in previous.items():
        # getsignal returns None for a handler not installed from Python;
        # SIG_DFL is the closest installable equivalent.
        signal.signal(sig, signal.SIG_DFL if handler is None else handler)
