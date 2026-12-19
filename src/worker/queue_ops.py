"""Queue core: QUEUE_ROOT, paths, the Job record, enqueue, listings, transition lock.

The file-based job queue lives under QUEUE_ROOT, which is resolved from
DANCING_BEAR_WORKER_STATE_DIR on every read unless explicitly assigned. This
module is the only owner of QUEUE_ROOT; the sibling modules reach it through
``_q``/``_ensure_dirs`` here at call time:

- ``queue_transitions``: claim, finish, retry, requeue, staged recovery
- ``queue_publish``: staging and no-clobber publishing to pending/
- ``queue_shutdown``: shutdown-timeout markers and their recovery
- ``queue_maintenance``: stale-job reaping, error requeue, purge
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING

from core.date_utils import iso_now, now_utc, parse_iso_utc_strict
from core.fileutil import atomic_write_json, load_json_object, safe_load_json
from worker._helpers import (
    FIELD_UPDATED_AT,
    get_worker_state_dir,
)

_log = logging.getLogger(__name__)

_QUEUE_ROOT_ATTR = "QUEUE_ROOT"

if TYPE_CHECKING:
    # Declared for the type checker only: at runtime QUEUE_ROOT is served by
    # the module ``__getattr__`` below unless something assigns it.
    QUEUE_ROOT: Path
else:

    def __getattr__(name: str) -> Path:
        """Resolve ``QUEUE_ROOT`` at read time (PEP 562).

        There is deliberately no module-level ``QUEUE_ROOT`` assignment: an
        import-time value would freeze whatever ``DANCING_BEAR_WORKER_STATE_DIR``
        held when this module was first imported, and callers that pass
        ``root=q.QUEUE_ROOT`` explicitly would keep using it after the variable
        changed.  Each read of ``q.QUEUE_ROOT`` therefore calls
        ``get_worker_state_dir("queue")``.

        Assigning ``q.QUEUE_ROOT = path`` stores it in the module ``__dict__``,
        which Python consults before this hook, so an explicit override wins
        until it is deleted (``del q.QUEUE_ROOT``; ``mock.patch.object`` does
        this on exit).  Defined outside ``TYPE_CHECKING`` so mypy keeps
        reporting unknown attributes of this module instead of typing them all
        as ``Path``.
        """
        if name == _QUEUE_ROOT_ATTR:
            return get_worker_state_dir("queue")
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


QUEUE_FOLDERS: tuple[str, ...] = ("pending", "processing", "done", "error")
_JOB_SUFFIX = ".json"
# Written by start_processing; identifies one claim of a job so a worker whose
# job was requeued (and possibly re-claimed elsewhere) cannot complete it.
CLAIM_TOKEN_FIELD = "claim_token"  # nosec B105 - JSON field name, not a secret
# Written into a staged record, fresh, before it is published to pending/.
# Claim and finish keep it, so a queue record carrying a staged file's value
# proves that staged file was already published (see _published_copy_of).
REQUEUE_ID_FIELD = "requeue_id"
_TRANSITION_LOCK_NAME = ".transitions.lock"
# Record statuses that name their own destination folder (see _write_finished).
_TERMINAL_FOLDERS: tuple[str, ...] = ("done", "error")


def _q(root: Path | None) -> Path:
    """Return *root* if given, otherwise the current ``QUEUE_ROOT``.

    ``QUEUE_ROOT`` is an explicit assignment when one is in effect, and is
    otherwise resolved from ``DANCING_BEAR_WORKER_STATE_DIR`` at call time, so
    ``_q(None)`` and ``q.QUEUE_ROOT`` always agree and neither depends on when
    this module was imported.

    Raises:
        Any exception raised by ``get_worker_state_dir`` propagates to the
        caller.  There is no fallback path: a silent fallback could point the
        queue somewhere the caller did not choose.
    """
    if root is not None:
        return root
    override = globals().get(_QUEUE_ROOT_ATTR)
    if override is not None:
        return Path(override)
    return get_worker_state_dir("queue")


def _queue_paths(root: Path | None = None) -> dict[str, Path]:
    """The four queue folders under root, without creating them."""
    r = _q(root)
    return {
        "pending": r / "pending",
        "processing": r / "processing",
        "done": r / "done",
        "error": r / "error",
    }


def _ensure_dirs(root: Path | None = None) -> dict[str, Path]:
    paths = _queue_paths(root)
    for p in paths.values():
        p.mkdir(parents=True, exist_ok=True)
    return paths


@dataclass
class Job:
    id: str
    type: str
    payload: dict[str, object]
    priority: int = 5
    not_before: str = ""
    attempts: int = 0
    max_attempts: int = 3
    timeout_sec: int = 0  # 0 = use daemon-level job_timeout; >0 = per-job override
    enqueued_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, object]:
        d = asdict(self)
        if not d.get("enqueued_at"):
            d["enqueued_at"] = iso_now()
        d[FIELD_UPDATED_AT] = iso_now()
        return d


def _job_path(folder: Path, job_id: str) -> Path:
    return folder / f"{job_id}{_JOB_SUFFIX}"


def enqueue(job: Job, *, root: Path | None = None) -> Path:
    """Enqueue a job by writing it to pending/ with atomic rename.

    Raises:
        ValueError: if not_before is set but is not a parseable ISO timestamp.
            Rejecting at entry keeps an unschedulable job off disk, rather
            than surfacing the problem later as a skipped job in list_pending.
    """
    paths = _ensure_dirs(root)
    if not job.not_before:
        # default: immediately eligible
        job.not_before = iso_now()
    else:
        parse_iso_utc_strict(job.not_before)  # raises ValueError on bad input
    data = job.to_dict()
    path = _job_path(paths["pending"], job.id)
    atomic_write_json(path, data)
    return path


def _list_job_paths(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return [p for p in folder.iterdir() if p.is_file() and p.suffix == _JOB_SUFFIX]


def _is_due(p: Path, data: dict[str, object], now: datetime) -> bool:
    """True when the job's not_before is absent or has passed; unparseable means not due."""
    nb = str(data.get("not_before") or "")
    if not nb:
        return True
    try:
        return parse_iso_utc_strict(nb) <= now
    except ValueError as exc:
        # An unparseable schedule means "we do not know when this is due",
        # so treat it as not-yet-due and leave it in pending/. Previously
        # this fell through to eligible=True, which silently ran a
        # deliberately deferred job immediately behind a debug log.
        _log.warning("Skipping job %s: unparseable not_before %r (%s)", p.name, nb, exc)
        return False


def _pending_sort_key(item: tuple[Path, dict[str, object]]) -> tuple[int, str]:
    """Order by priority, then enqueued_at."""
    d = item[1]
    raw_pri = d.get("priority")
    try:
        pri = int(raw_pri) if isinstance(raw_pri, (int, float, str)) else 5
    except (ValueError, OverflowError):
        # A non-numeric priority string sorts as the default instead of
        # raising out of sort() and hiding every other pending job.
        pri = 5
    enq = str(d.get("enqueued_at") or "9999-12-31T23:59:59Z")
    return (pri, enq)


def list_pending(root: Path | None = None) -> list[tuple[Path, dict[str, object]]]:
    paths = _ensure_dirs(root)
    items: list[tuple[Path, dict[str, object]]] = []
    now = now_utc()
    for p in _list_job_paths(paths["pending"]):
        data = safe_load_json(p, default={})
        if not isinstance(data, dict):
            # A JSON array or scalar is not a job; skipping it keeps one bad
            # file from aborting the listing of every other pending job.
            _log.warning("Skipping job %s: record is not a JSON object", p.name)
            continue
        if _is_due(p, data, now):
            items.append((p, data))
    items.sort(key=_pending_sort_key)
    return items


def _rename(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.replace(dst)


class _TransitionLockTimeout(Exception):
    """Raised when ``_transition_lock`` cannot acquire the lock within its timeout.

    Follows the ``_NoClobberRaceLost`` naming convention of ``queue_publish``.
    Callers that need a best-effort-only attempt (e.g.
    ``drain_live_threads`` after the shutdown deadline has passed) catch this
    and continue rather than blocking indefinitely.
    """


def _acquire_flock(fh: IO[str], timeout: float | None) -> None:
    """Take an exclusive flock on ``fh``; blocks when ``timeout`` is None.

    Raises _TransitionLockTimeout if the lock is still held after ``timeout`` seconds.
    """
    import fcntl

    if timeout is None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return
    # Non-blocking loop with short sleeps until the timeout elapses.
    deadline = time.monotonic() + timeout
    _POLL_INTERVAL = 0.05  # seconds between acquisition attempts
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _TransitionLockTimeout(
                    f"could not acquire transition lock within {timeout:.1f}s"
                ) from None
            time.sleep(min(_POLL_INTERVAL, remaining))


@contextmanager
def _transition_lock(root: Path | None, timeout: float | None = None) -> Iterator[None]:
    """Serialise processing/ transitions across threads and processes.

    Held by every transition that removes a processing/ record (finish,
    retry, requeue, reap) and by staged-requeue recovery, so recovery never
    publishes a staged file another transition is still writing, and an
    ownership check stays valid until its transition completes. Each entry
    opens its own descriptor, so threads of one process exclude each other
    too. No-op where ``fcntl`` is unavailable.

    When ``timeout`` is given (not None), the call raises ``_TransitionLockTimeout``
    rather than blocking indefinitely if the lock cannot be acquired within
    that many seconds. Omitting it (the default) preserves the original
    blocking behaviour for all existing callers; only ``drain_live_threads``
    passes a timeout, to avoid exceeding the shutdown grace period.
    """
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX platform
        yield
        return
    lock_path = _q(root) / _TRANSITION_LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as fh:
        _acquire_flock(fh, timeout)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def list_processing(root: Path | None = None) -> list[tuple[Path, dict[str, object]]]:
    """Return list of (path, data) for jobs currently in processing/."""
    paths = _ensure_dirs(root)
    items: list[tuple[Path, dict[str, object]]] = []
    for p in _list_job_paths(paths["processing"]):
        items.append((p, load_json_object(p) or {}))
    return items


def list_error(root: Path | None = None) -> list[tuple[Path, dict[str, object]]]:
    """Return list of (path, data) for jobs currently in error/."""
    paths = _ensure_dirs(root)
    items: list[tuple[Path, dict[str, object]]] = []
    for p in _list_job_paths(paths["error"]):
        items.append((p, load_json_object(p) or {}))
    return items


def find_job_path_by_id(job_id: str, root: Path | None = None) -> Path | None:
    """Return the path for a job id across folders or None."""
    paths = _ensure_dirs(root)
    for folder in QUEUE_FOLDERS:
        p = _job_path(paths[folder], job_id)
        if p.exists():
            return p
    return None


def _parse_timestamp_safe(ts_str: str, path: Path, field_name: str) -> datetime | None:
    """Parse an ISO timestamp string safely, returning None on failure."""
    if not ts_str:
        return None
    try:
        return parse_iso_utc_strict(ts_str)
    except Exception as exc:
        _log.debug("Invalid %s '%s' for %s: %s", field_name, ts_str, path, exc)
        return None


def _get_file_mtime(path: Path) -> datetime | None:
    """Get file modification time as datetime, or None on failure."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except Exception as exc:
        _log.debug("Failed to stat %s: %s", path, exc)
        return None
