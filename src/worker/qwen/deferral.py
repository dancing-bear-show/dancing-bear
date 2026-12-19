"""Deferral bound: a per-job side-channel file counting deferrals by reason.

A side-channel file, since q.retry() reloads the job from disk and never
persists an in-memory payload mutation.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from core.secrets import mask_text
from worker.qwen import confinement, contract, jobfiles
from worker.qwen_telemetry import describe_exception

_log = logging.getLogger(__name__)


_DEFERRAL_SUFFIX = ".json"


def _deferral_path(job_id: str) -> Path:
    return jobfiles.job_scoped_path(jobfiles._deferral_dir(), job_id, _DEFERRAL_SUFFIX)


def _load_deferral_state(job_id: str) -> dict[str, object]:
    path = _deferral_path(job_id)
    try:
        state = json.loads(confinement._read_text_no_follow(path))
    except (OSError, ValueError):
        return {}
    # Valid JSON that is not an object (null, a list, a number) is as corrupt
    # as unparseable bytes: treat it as empty rather than letting dict() raise
    # and turn every later attempt of this job into terminal-internal-error.
    return dict(state) if isinstance(state, dict) else {}


def _as_int(value: object, default: int) -> int:
    return int(value) if isinstance(value, (int, float, str)) else default


def _as_float(value: object, default: float) -> float:
    return float(value) if isinstance(value, (int, float, str)) else default


def _record_deferral(job_id: str, reason: str) -> int:
    """Record one deferral under reason in the side-channel file; returns the

    running total deferral count for job_id (not a terminal-limit verdict —
    that is a separate decision made by _deferral_limit_verdict against the
    same on-disk state, so the raw count stays directly observable/testable).
    """
    state = _load_deferral_state(job_id)
    count = _as_int(state.get("count", 0), 0) + 1
    raw_reasons = state.get("reasons")
    reasons = dict(raw_reasons) if isinstance(raw_reasons, dict) else {}
    reasons[reason] = _as_int(reasons.get(reason, 0), 0) + 1
    first_deferred_at = _as_float(state.get("first_deferred_at"), time.time())
    new_state = {"count": count, "reasons": reasons, "first_deferred_at": first_deferred_at}
    jobfiles._write_job_file(_deferral_path(job_id), json.dumps(new_state))
    return count


def _dominant_deferral_reason(job_id: str) -> str | None:
    state = _load_deferral_state(job_id)
    raw_reasons = state.get("reasons")
    reasons = raw_reasons if isinstance(raw_reasons, dict) else {}
    if not reasons:
        return None
    return str(max(reasons, key=lambda k: _as_int(reasons.get(k, 0), 0)))


def _deferral_limit_verdict(job_id: str, count: int) -> str | None:
    """Return the exact "terminal-deferral-limit: <dominant reason>" outcome

    string once job_id's deferral count or wall-clock age crosses the
    configured ceiling, else None. Reads first_deferred_at back off the same
    on-disk state _record_deferral just wrote.
    """
    state = _load_deferral_state(job_id)
    first_deferred_at = _as_float(state.get("first_deferred_at"), time.time())
    wallclock_min = (time.time() - first_deferred_at) / 60
    if (
        count >= contract.THRESHOLDS.deferral_ceiling_count
        or wallclock_min >= contract.THRESHOLDS.deferral_wallclock_ceiling_min
    ):
        reason = _dominant_deferral_reason(job_id)
        return f"terminal-deferral-limit: {reason}" if reason else "terminal-deferral-limit"
    return None


def _clear_deferral_state(job_id: str) -> None:
    """Delete the deferral side-channel file on any terminal exit for this job id.

    Called after the job's outcome is decided, so a failure here is logged
    and never changes that outcome. An unsafe id never had a deferral file
    (every path builder refuses it), so there is nothing to clear.

    Deliberately not job_scoped_path: that refuses a symlink, and raising
    here would escape the handler's boundary. Unlink removes a planted
    symlink itself and never its target, so clearing one is safe and
    leaves the directory clean.
    """
    if not jobfiles.is_safe_job_id(job_id):
        return
    try:
        (jobfiles._deferral_dir() / jobfiles._job_file_name(job_id, _DEFERRAL_SUFFIX)).unlink()
    except FileNotFoundError:  # nosec B110 - nothing to clear, e.g. a job that never deferred
        pass
    except OSError as exc:
        _log.warning(
            "qwen: could not delete deferral state for %s: %s",
            mask_text(job_id),
            describe_exception(exc),
        )


def _deferral_outcome(job_id: str, reason: str, outcome: str) -> str:
    """Record one deferral; return outcome, or the terminal limit verdict once reached."""
    count = _record_deferral(job_id, reason)
    return _deferral_limit_verdict(job_id, count) or outcome
