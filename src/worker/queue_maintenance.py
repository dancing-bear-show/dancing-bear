"""Queue maintenance: reap stale processing jobs, requeue errors, purge old records."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.coerce import coerce_int
from core.date_utils import iso_now, now_utc
from core.fileutil import atomic_write_json, load_json_object, safe_load_json
from worker import queue_ops as q
from worker import queue_transitions as qt
from worker._helpers import FIELD_UPDATED_AT, ISO_DATETIME_FORMAT
from worker.queue_ops import CLAIM_TOKEN_FIELD

_log = logging.getLogger(__name__)


def _apply_max_attempts(data: dict, new_max_attempts: int) -> None:
    """Set max_attempts on data, logging if the value cannot be coerced."""
    try:
        data["max_attempts"] = int(new_max_attempts)
    except Exception as exc:
        _log.debug("Invalid new_max_attempts=%s: %s", new_max_attempts, exc)


def _strip_error_field(data: dict, job_path: Path) -> None:
    """Move data['error'] to data['last_error'] and remove the original key."""
    data["last_error"] = str(data.get("error"))
    try:
        del data["error"]
    except Exception as exc:
        _log.debug("Failed to strip error field for %s: %s", job_path, exc)


def _remove_job_file(job_path: Path) -> None:
    """Unlink the old job file after its replacement is written, logging on failure.

    Used by requeue_error(), which writes the new job file first and then
    removes the old one. The message stays generic because the path itself
    identifies which queue directory the job came from.
    """
    try:
        job_path.unlink(missing_ok=True)
    except Exception as exc:
        _log.debug("Failed to remove job file %s: %s", job_path, exc)


def requeue_error(
    job_path: Path,
    *,
    delay_sec: int = 0,
    root: Path | None = None,
    reset_attempts: bool = False,
    new_max_attempts: int | None = None,
) -> Path:
    """Move an error job back to pending/ with updated metadata.

    - delay_sec: set not_before to now+delay
    - reset_attempts: set attempts to 0 (so retries are allowed)
    - new_max_attempts: optionally override max_attempts
    """
    data = load_json_object(job_path)
    if data is None:
        # Requeueing would publish an empty record to pending/ and delete the
        # only copy of whatever the error file held; leave it for inspection.
        raise ValueError(f"error record is missing or not a JSON object: {job_path}")
    data["attempts"] = 0 if reset_attempts else int(data.get("attempts", 0))
    if new_max_attempts is not None:
        _apply_max_attempts(data, new_max_attempts)
    nb = now_utc() + timedelta(seconds=int(delay_sec))
    data["not_before"] = nb.strftime(ISO_DATETIME_FORMAT)
    data[FIELD_UPDATED_AT] = iso_now()
    data["status"] = "pending"
    if data.get("error"):
        _strip_error_field(data, job_path)
    paths = q._ensure_dirs(root)
    new_path = q._job_path(paths["pending"], job_path.stem)
    atomic_write_json(new_path, data)
    _remove_job_file(job_path)
    return new_path


def _reap_resolve_start_time(data: dict[str, object], p: Path) -> datetime | None:
    """Resolve the effective start time for a processing job."""
    raw_started = data.get("processing_started_at")
    field_name = "processing_started_at"
    if not raw_started:
        raw_started = data.get("updated_at")
        field_name = "updated_at"
    started = q._parse_timestamp_safe(str(raw_started or ""), p, field_name)
    if not started:
        started = q._get_file_mtime(p)
    return started


@dataclass(frozen=True)
class ReapJobContext:
    """Bundle of state for moving a single stale processing job back to pending."""

    p: Path
    paths: dict[str, Path]
    age: int
    job_timeout: int
    job_id: str
    claim_token: str | None = None


def _reap_move_to_pending(ctx: ReapJobContext, log: logging.Logger) -> bool:
    """Requeue a stale processing job, writing its metadata before it is published.

    Passes the claim token observed before the lock to ``_stage_and_requeue``,
    which revalidates it under the lock.  A token mismatch means the job was
    reclaimed between the stale check and the transition; nothing is written.
    """
    reason = f"reaped after {ctx.age}s (timeout {ctx.job_timeout}s)"
    try:
        new_path = qt._stage_and_requeue(
            ctx.p, ctx.paths["pending"], reason, expected_token=ctx.claim_token
        )
    except Exception as exc:
        log.debug("Failed to reap stale job %s: %s", ctx.job_id, exc)
        return False
    if new_path is None:
        log.debug("Stale job %s not requeued (gone, or pending/ copy exists)", ctx.job_id)
        return False
    return True


def effective_job_timeout(data: dict, default_timeout: int) -> int:
    """Resolve the per-job ``timeout_sec`` override, falling back to the default.

    Any value ``int()`` rejects -- None, a list, "abc", NaN, or +/-Infinity
    (which ``json`` decodes from a hand-edited record) -- means "no override".
    """
    per_job = coerce_int(data.get("timeout_sec"))
    return per_job if per_job > 0 else default_timeout


def _reap_one_job(
    p: Path, job_timeout: int, paths: dict, now: datetime, log: logging.Logger
) -> str | None:
    """Reap one processing job if stale. Returns its job_id if reaped, else None.

    A record that is not a JSON object is skipped with a warning rather than
    raising out of the caller's loop and leaving every later job unreaped.
    """
    data = safe_load_json(p, default={})
    if not isinstance(data, dict):
        log.warning("Not reaping %s: record is not a JSON object", p.name)
        return None
    started = _reap_resolve_start_time(data, p)
    if not started:
        return None

    age = int((now - started).total_seconds())
    effective_timeout = effective_job_timeout(data, job_timeout)
    if effective_timeout <= 0 or age < effective_timeout:
        return None

    job_id = p.stem
    # Capture the claim token observed before acquiring the transition lock.
    # _reap_move_to_pending passes it to _stage_and_requeue, which revalidates
    # it under the lock: a mismatch means this generation of the job finished
    # and was re-claimed while we were deciding to requeue it.
    observed_token = str(t) if (t := data.get(CLAIM_TOKEN_FIELD)) else None
    log.warning(
        "Reaping stale processing job %s (age %ds >= timeout %ds); moving back to pending/",
        job_id,
        age,
        effective_timeout,
    )
    reap_ctx = ReapJobContext(
        p=p,
        paths=paths,
        age=age,
        job_timeout=effective_timeout,
        job_id=job_id,
        claim_token=observed_token,
    )
    return job_id if _reap_move_to_pending(reap_ctx, log) else None


def reap_stale_processing_jobs(
    job_timeout: int,
    *,
    root: Path | None = None,
) -> list[str]:
    """Move processing jobs older than their effective timeout back to pending/."""
    paths = q._ensure_dirs(root)
    now = now_utc()
    reaped: list[str] = []

    for p in q._list_job_paths(paths["processing"]):
        job_id = _reap_one_job(p, job_timeout, paths, now, _log)
        if job_id:
            reaped.append(job_id)

    return reaped


def _purge_file(p: Path, now: datetime, older_than_sec: int, *, dry_run: bool = False) -> bool:
    """Attempt to purge a single job file if older than threshold; with
    dry_run, report whether it would be purged without removing it."""
    try:
        mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=UTC)
        age = int((now - mtime).total_seconds())
        if age < older_than_sec:
            return False
        if not dry_run:
            p.unlink(missing_ok=True)
        return True
    except Exception as exc:
        _log.debug("Failed purge for %s: %s", p, exc)
        return False


def purge(
    older_than_sec: int,
    *,
    root: Path | None = None,
    folders: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, int]:
    """Delete jobs in given folders older than threshold; returns counts per
    folder. dry_run returns the counts that would be deleted, deleting and
    creating nothing."""
    paths = q._queue_paths(root) if dry_run else q._ensure_dirs(root)
    now = now_utc()
    targets = folders or ["done", "error"]
    out: dict[str, int] = dict.fromkeys(targets, 0)
    for name in targets:
        folder = paths.get(name)
        if not folder:
            continue
        for p in q._list_job_paths(folder):
            if _purge_file(p, now, older_than_sec, dry_run=dry_run):
                out[name] += 1
    return out
