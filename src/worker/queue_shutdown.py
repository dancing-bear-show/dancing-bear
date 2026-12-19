"""Shutdown-timeout markers: durable requeue intent for an interrupted drain.

The shutdown drain writes a marker beside each processing/ record before it
tries to requeue it, and removes it once the attempt returns. A marker that
survives is read at the next start, which requeues the record if the claim
token encoded in the marker still matches it.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from worker import queue_ops as q
from worker import queue_transitions as qt
from worker.queue_ops import _JOB_SUFFIX
from worker.queue_transitions import SHUTDOWN_REQUEUE_REASON

_log = logging.getLogger(__name__)

# Written by the shutdown drain before each requeue attempt and removed once
# the attempt returns; one that survives marks a drain that timed out, failed,
# or was killed mid-call, with the processing/ record possibly untouched.
# The full marker filename is "<job_id>.json.shutdown-timeout.<token>", with
# an empty trailing segment when the original claim had no token to record.
# recover_shutdown_timeout_markers() reads it at startup, passes the encoded
# token through as requeue_processing's claim_token, and force-requeues the
# corresponding processing/ record regardless of job_timeout -- but only if
# that atomic ownership check still finds the original claim in place.
_SHUTDOWN_TIMEOUT_MARKER_SUFFIX = ".shutdown-timeout"


# A marker name is "<job_id>.json.shutdown-timeout.<token>", where <token> is
# empty or a claim token as start_processing writes it (uuid4().hex). Anything
# else merely contains the marker text -- a staged requeue or record of a job
# whose id embeds it -- and must not be parsed, let alone unlinked, as a marker.
_SHUTDOWN_MARKER_RE = re.compile(
    rf"(?P<job_id>.+){re.escape(_JOB_SUFFIX + _SHUTDOWN_TIMEOUT_MARKER_SUFFIX)}"
    r"\.(?P<token>[0-9a-f]{32})?"
)


def _shutdown_marker_path(job_id: str, claim_token: str | None, root: Path | None) -> Path:
    """Return the marker path for ``job_id``/``claim_token`` (see _SHUTDOWN_MARKER_RE).

    Raises ValueError for a token recovery could not parse back: such a
    marker would be ignored at startup, so writing it would only look like
    recovery intent.
    """
    token_part = claim_token if claim_token is not None else ""
    name = f"{job_id}{_JOB_SUFFIX}{_SHUTDOWN_TIMEOUT_MARKER_SUFFIX}.{token_part}"
    if not _SHUTDOWN_MARKER_RE.fullmatch(name):
        raise ValueError(f"not a valid shutdown-timeout marker name: {name!r}")
    return q._ensure_dirs(root)["processing"] / name


def write_shutdown_timeout_marker(
    job_id: str, claim_token: str | None, root: Path | None = None
) -> None:
    """Write a zero-byte sentinel beside processing/<job_id>.json.

    Written by the shutdown drain before each requeue attempt, so a drain
    that times out, fails, or is killed while the call is stalled still
    leaves durable recovery intent.  recover_shutdown_timeout_markers() reads it at
    startup and force-requeues the corresponding record regardless of
    job_timeout.  Writing requires no lock: the file sits beside the job
    record and does not modify it.

    ``claim_token`` is encoded into the marker's filename (a bare hex uuid,
    filename-safe with no separators of its own) so recovery can pass it as
    ``requeue_processing``'s ``claim_token`` and get the same atomic
    ownership check every other requeue path uses. A token that is neither
    empty nor 32 hex digits raises ValueError: recovery would not parse the
    marker back. Without the token, recovery
    would requeue by job id alone: if another worker's own reaper reclaims
    this stem with a new token before the next startup runs, an
    unauthenticated recovery would steal that worker's live claim instead of
    the original stranded one. Pass ``None`` when the drain attempt itself
    had no token to record (mirrors ``requeue_processing``'s own
    "explicit None still verifies tokenless" semantics).
    """
    _shutdown_marker_path(job_id, claim_token, root).touch()


def remove_shutdown_timeout_marker(
    job_id: str, claim_token: str | None, root: Path | None = None
) -> None:
    """Remove the shutdown-timeout marker ``write_shutdown_timeout_marker`` wrote.

    Called once the drain's requeue_processing call returns normally: the
    marker's recovery intent is no longer needed, and leaving it in place
    would make recover_shutdown_timeout_markers() attempt a spurious requeue
    of a processing/ record that is already gone at the next startup. A
    missing marker (it was never written, or already cleaned up) is a no-op,
    not an error -- this is always called defensively.
    """
    _shutdown_marker_path(job_id, claim_token, root).unlink(missing_ok=True)


def _discard_shutdown_marker(marker: Path) -> None:
    """Unlink ``marker``; log a failure instead of raising.

    Used inside ``recover_shutdown_timeout_markers``' loop, where one
    undeletable marker must not abandon recovery of the rest. A marker left
    behind is harmless: the next recovery re-verifies it by claim token, and
    once its record is gone it is removed as stale.
    """
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        _log.warning(
            "Could not remove shutdown-timeout marker %s: %s; left for the next recovery",
            marker.name,
            exc,
        )


def recover_shutdown_timeout_markers(root: Path | None = None) -> list[str]:
    """Requeue any processing/ jobs that have a shutdown-timeout marker.

    Called at startup alongside recover_staged_requeues.  For each
    ``*.json.shutdown-timeout.<token>`` sentinel in processing/:

    - If the corresponding ``*.json`` record still exists, call
      requeue_processing with the token encoded in the marker's filename as
      ``claim_token`` (an empty token segment means the original drain
      attempt itself had no token, and is passed through as ``None`` so the
      same atomic tokenless-verification path applies). This is the same
      ownership check every other requeue call makes: if another worker's
      own reaper has since reclaimed this stem with a different token, the
      requeue is refused rather than stealing that worker's live claim, and
      the marker is removed as stale (the original job this marker was for
      is gone regardless of what currently occupies the stem).
    - Once the processing/ record is gone (finished or already requeued), the
      marker is removed so it does not trigger a spurious double-requeue.

    A filesystem error on one marker (probing its record, requeueing it, or
    unlinking the marker) is logged and that marker is left for the next
    recovery; it never aborts recovery of the others. ``run_daemon`` and
    ``run_once`` also isolate each startup recovery via ``_recover_at_start``.

    Returns the job ids that were requeued (not just recovered).
    """
    paths = q._ensure_dirs(root)
    requeued: list[str] = []
    for marker in list(paths["processing"].iterdir()):
        parsed = _SHUTDOWN_MARKER_RE.fullmatch(marker.name)
        if parsed is None:
            continue
        job_id = parsed["job_id"]
        expected_token = parsed["token"]
        proc_path = q._job_path(paths["processing"], job_id)
        try:
            if not proc_path.exists():
                # Job already finished or requeued on its own; clean up stale marker.
                _discard_shutdown_marker(marker)
                continue
            result = qt.requeue_processing(
                job_id, reason=SHUTDOWN_REQUEUE_REASON, root=root, claim_token=expected_token
            )
        except Exception as exc:
            _log.warning(
                "Could not recover shutdown-timeout job %s: %s; "
                "marker left in place for next startup attempt",
                job_id,
                exc,
            )
            continue
        if result is not None:
            requeued.append(job_id)
            _log.info("recovered shutdown-timeout job %s", job_id)
        else:
            # Either the job already left processing/, or (with a token
            # recorded) a different worker's claim now occupies the stem --
            # requeue_processing refuses to touch it in that case rather than
            # stealing that worker's live claim. Either way the marker refers
            # to a job that is no longer this marker's to recover.
            _log.debug(
                "Shutdown-timeout marker for %s not requeued (gone, already "
                "pending, or claim since reclaimed by another worker)",
                job_id,
            )
        # Remove the marker regardless: either the job was requeued, or it is
        # gone/reclaimed and a stale marker on the next startup would be a
        # no-op (or worse, another refused steal attempt) anyway.
        _discard_shutdown_marker(marker)
    return requeued
