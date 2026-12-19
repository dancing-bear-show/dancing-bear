"""Concurrency lock: O_EXCL-style acquire, held around the model call only.

The lock is process-wide (one model call at a time), keyed by
``jobfiles._lock_path()``. Every acquisition carries a unique token so
compare-and-delete never removes another holder's lock.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from worker.qwen import contract, guards, jobfiles
from worker.qwen.contract import JOB_TYPE

_log = logging.getLogger(__name__)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _pid_is_worker(pid: int) -> bool | None:
    """Whether pid's command line names a worker process.

    Tri-state: True / False when ps answered, None when it could not (ps
    missing, timed out, or a nonzero exit). None is "unknown", never "not a
    worker": callers must not treat an unreadable process table as
    permission to reclaim a lock.
    """
    import subprocess  # nosec B404 - subprocess imported deliberately for ps; call site below carries its own review

    try:
        result = subprocess.run(  # nosec B603 B607 - fixed argv with an int pid, no shell
            ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5
        )
    except Exception:  # nosec B110 - unreadable process table: report unknown, the caller retains the lock
        return None
    if result.returncode != 0:
        return None
    return "worker" in result.stdout


@dataclass(frozen=True)
class _LockHolder:
    """One acquisition of the lock, as recorded in the lock file.

    token is unique per acquisition. pid alone cannot tell two acquisitions
    apart - a worker runs several qwen handlers as threads of one process -
    so equality (and therefore every compare-and-delete) includes it. The
    pid/started_at pair still drives the staleness verdict, exactly as
    qwen-admin reads it. A lock file written before the token existed
    reads back with token None.
    """

    pid: int
    started_at: float
    token: str | None = None


def _read_lock_holder(lock_path: Path) -> _LockHolder | None:
    try:
        raw = json.loads(lock_path.read_text())
    except (OSError, ValueError):
        # ValueError, not just JSONDecodeError: an overlong integer in the
        # file makes json.loads raise a plain ValueError (int-string limit).
        return None
    try:
        token = raw.get("token")
        return _LockHolder(
            pid=int(raw["pid"]),
            started_at=float(raw["started_at"]),
            token=token if isinstance(token, str) else None,
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _lock_verdict(holder: _LockHolder, now: float) -> str:
    """Return "absent"|"active"|"SUSPECT"|"STALE" for an existing lock holder."""
    if not _pid_alive(holder.pid):
        return "STALE"
    age = now - holder.started_at
    if age <= contract.THRESHOLDS.stale_ceiling_sec:
        return "active"
    return "SUSPECT"


def _try_acquire_lock(lock_path: Path) -> _LockHolder | None:
    """Atomically create lock_path holding {pid, started_at, token}.

    Returns the holder record written - the caller's proof of ownership,
    handed back to _release_lock - or None if the lock already exists.
    Ownership travels with the acquisition rather than living in a
    per-path table: with several handler threads in one process, a table
    keyed by lock path let a later acquisition overwrite an earlier one's
    entry, and the earlier thread's release then deleted the newer lock.

    The payload is written to a private temp file first and then hard-linked
    into place. os.link fails with FileExistsError exactly as O_EXCL does,
    but the lock never exists in an empty, half-written state: an O_EXCL
    create followed by a separate write left a window in which a second
    thread would read an empty lock, judge it corrupt, and reclaim a live one.
    """
    import tempfile

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    holder = _LockHolder(pid=os.getpid(), started_at=time.time(), token=uuid.uuid4().hex)
    payload = json.dumps(
        {"pid": holder.pid, "started_at": holder.started_at, "token": holder.token}
    )
    fd, tmp_name = tempfile.mkstemp(dir=str(lock_path.parent), prefix=".model.lock.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload.encode("utf-8"))
        try:
            os.link(tmp_name, str(lock_path))
        except FileExistsError:
            return None
        return holder
    finally:
        os.unlink(tmp_name)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:  # nosec B110 - already gone is the state we wanted
        pass


def _restore_lock(tombstone: Path, lock_path: Path) -> None:
    """Put a lock we should not have taken back under its real name.

    os.link, not os.rename: link refuses to overwrite, so if a third job
    acquired the (briefly absent) lock in between, its lock is kept and the
    one we moved aside is dropped - the alternative would delete a live
    holder's lock a second time.
    """
    try:
        os.link(str(tombstone), str(lock_path))
    except FileExistsError:
        _log.warning("qwen: %s was re-acquired while a mistaken reclaim was undone", lock_path)
    finally:
        _unlink_quietly(tombstone)


def _remove_lock_if_held_by(lock_path: Path, expected: _LockHolder | None) -> bool:
    """Compare-and-delete: remove lock_path only if it still records expected.

    Inspect-then-unlink is a race: between reading a stale holder and the
    unlink, another job can reclaim that lock and acquire its own, and the
    unlink would then delete the NEW holder's lock. Instead the lock is
    first renamed to a name unique to this attempt - an atomic step that
    takes exactly one file out of play - and the file actually taken is
    re-read. Only if it is still the holder that was judged removable is it
    deleted; otherwise it belongs to someone else and is put back.

    (An O_EXCL "reclaim mutex" sidecar was rejected: acquire and release do
    not take it, so a release+acquire could still land between the re-read
    and the unlink.)

    Returns True when the lock is gone (removed here, or already absent).
    """
    tombstone = lock_path.with_name(f".{lock_path.name}.reclaim.{uuid.uuid4().hex}")
    try:
        os.rename(str(lock_path), str(tombstone))
    except FileNotFoundError:
        return True
    if _read_lock_holder(tombstone) == expected:
        _unlink_quietly(tombstone)
        return True
    _restore_lock(tombstone, lock_path)
    return False


def _reclaim_lock(lock_path: Path, expected: _LockHolder | None) -> _LockHolder | None:
    """Remove a STALE/reclaimable lock still held by expected, then re-attempt acquisition.

    expected is None for a lock that was unreadable or corrupt when inspected.
    Returns the new holder record on acquisition, else None.
    """
    if not _remove_lock_if_held_by(lock_path, expected):
        return None
    return _try_acquire_lock(lock_path)


def _suspect_is_reclaimable(holder: _LockHolder) -> bool:
    """SUSPECT rule: reclaim only when the holder is confirmed not to be a
    worker process, or the lane is empty. An unknown answer from ps keeps
    the lock (fail safe)."""
    is_worker = _pid_is_worker(holder.pid)
    if is_worker is None:
        _log.warning(
            "qwen: cannot confirm whether lock holder pid %s is a worker; keeping its lock",
            holder.pid,
        )
        return False
    return not is_worker or guards._lane_depth(JOB_TYPE) == 0


def _handle_existing_lock(lock_path: Path) -> _LockHolder | None:
    """Inspect an existing lock; reclaim if STALE or reclaimable SUSPECT.

    Returns the new holder record if this call acquired the lock, else None.
    """
    holder = _read_lock_holder(lock_path)
    if holder is None:
        # Unreadable/corrupt lock file: treat as stale and reclaim.
        return _reclaim_lock(lock_path, None)
    verdict = _lock_verdict(holder, time.time())
    if verdict == "STALE" or (verdict == "SUSPECT" and _suspect_is_reclaimable(holder)):
        return _reclaim_lock(lock_path, holder)
    return None


def _acquire_lock_with_wait(
    lock_path: Path, wait_ceiling_sec: float | None = None
) -> _LockHolder | None:
    """Poll for the lock up to wait_ceiling_sec. Returns the holder record on acquisition."""
    ceiling = contract.THRESHOLDS.wait_ceiling_sec if wait_ceiling_sec is None else wait_ceiling_sec
    deadline = time.time() + ceiling
    acquired = _try_acquire_lock(lock_path)
    while acquired is None and time.time() < deadline:
        acquired = _handle_existing_lock(lock_path)
        if acquired is None:
            time.sleep(contract.THRESHOLDS.lock_poll_interval_sec)
    return acquired


def _release_lock(lock_path: Path, mine: _LockHolder) -> None:
    """Release the acquisition recorded by mine, compare-and-delete like a reclaim.

    If that acquisition was reclaimed out from under us and someone else -
    another thread of this same process included - now holds lock_path,
    the token differs and their lock is left alone.
    """
    if not _remove_lock_if_held_by(lock_path, mine):
        _log.warning("qwen: %s is held by another job; leaving it in place on release", lock_path)


def _acquire_model_lock(job_id: str, wait_ceiling_sec: float | None = None) -> _LockHolder | None:
    """job_id-keyed public entry point over the real lock primitives above.

    _run_with_lock calls this (not _acquire_lock_with_wait directly) so it is
    the single seam that gates every model call; job_id is accepted for
    parity with _release_model_lock and future per-job diagnostics, but the
    lock itself is process-wide (contract.concurrency.scope: model call
    only), keyed by _lock_path(), not by job_id. Returns the acquisition's
    holder record, which the caller hands back to _release_model_lock, or
    None when the lock could not be taken.
    """
    del job_id  # the lock is process-wide, not per-job; kept for API symmetry
    return _acquire_lock_with_wait(jobfiles._lock_path(), wait_ceiling_sec)


def _release_model_lock(job_id: str, holder: _LockHolder) -> None:
    """job_id-keyed public entry point over _release_lock. See _acquire_model_lock."""
    del job_id
    _release_lock(jobfiles._lock_path(), holder)
