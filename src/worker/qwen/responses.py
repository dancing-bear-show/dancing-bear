"""Saved model responses: masked, capped diagnostics for failed jobs.

Only when a job fails after the model answered is its raw response kept,
masked and capped, at ``output_dir("qwen")/responses/<job_id>.txt`` (mode
0600). ``prune_responses`` backs ``worker purge --folders qwen-responses``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import stat
import time
from collections.abc import Iterator

from core.secrets import mask_text
from worker.qwen import contract, jobfiles
from worker.qwen_telemetry import describe_exception

_log = logging.getLogger(__name__)


MAX_PERSISTED_RESPONSE_BYTES = 256 * 1024


# Characters fed to mask_text. mask_text's cost grows quadratically on long
# unbroken word runs (64 KB of one word can take ~10 s on a slow machine),
# so only a diagnostic head is masked and persisted. _MASK_MARGIN_CHARS is
# added beyond the persist cap to ensure a secret that starts just before it
# is matched whole; the encoded result is then cut to MAX_PERSISTED_RESPONSE_BYTES
# before writing, so no bytes past the masked window reach disk.
_MASK_INPUT_CHARS = 64 * 1024


_MASK_MARGIN_CHARS = 4096


# _replace_file_at's temp name for a response: .<job_id>.txt.<uuid4 hex>.
_RESPONSE_TEMP_RE = re.compile(r"\.(.+)\.[0-9a-f]{32}")


def _is_response_name(name: str) -> bool:
    """True for a name _persist_response writes: <job_id>.txt or its temp file."""
    temp = _RESPONSE_TEMP_RE.fullmatch(name)
    base = temp.group(1) if temp else name
    return base.endswith(".txt") and jobfiles.is_safe_job_id(base[: -len(".txt")])


def _response_entries(dfd: int) -> list[tuple[float, str]]:
    """(mtime, name) of each regular file in dfd with a response name.

    Entries are lstat'd relative to dfd, so a symlink is skipped rather
    than followed, as is any name _persist_response does not write.
    """
    entries = []
    for name in os.listdir(dfd):
        if not _is_response_name(name):
            continue
        try:
            info = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except OSError:  # nosec B112 - removed concurrently; nothing to prune
            continue
        if stat.S_ISREG(info.st_mode):
            entries.append((info.st_mtime, name))
    return entries


def _expired_response_names(
    dfd: int, cutoff: float, *, max_files: int | None = None, keep: str | None = None
) -> list[str]:
    """Names of the responses in the directory dfd that pruning removes:
    those with an mtime before cutoff and, when max_files is set, all but
    the newest max_files responses.

    keep (a response just written) is never selected but occupies one of
    the max_files slots. Temp files count only toward the age limit, so a
    concurrent write in flight survives the cap. Only regular files with a
    response name are considered (see _response_entries).
    """
    room = None if max_files is None else max_files - (keep is not None)
    expired = []
    for mtime, name in sorted(_response_entries(dfd), reverse=True):
        if name == keep:
            continue
        counted = not name.startswith(".")
        if room is not None:
            room -= counted
        if mtime < cutoff or (counted and room is not None and room < 0):
            expired.append(name)
    return expired


def _prune_response_entries(
    dfd: int, cutoff: float, *, max_files: int | None = None, keep: str | None = None
) -> int:
    """Remove the responses _expired_response_names selects; return the count.

    Unlinks go through dfd; a failed unlink is logged and skipped. The
    caller holds _responses_lock(dfd), so no write can replace a selected
    name between its lstat and its unlink.
    """
    removed = 0
    for name in _expired_response_names(dfd, cutoff, max_files=max_files, keep=keep):
        try:
            os.unlink(name, dir_fd=dfd)
        except OSError as exc:
            _log.debug(
                "qwen: could not prune response %s (non-fatal): %s", name, describe_exception(exc)
            )
        else:
            removed += 1
    return removed


@contextlib.contextmanager
def _responses_lock(dfd: int) -> Iterator[None]:
    """Hold an exclusive flock on the responses/ descriptor dfd.

    Serializes _persist_response (write plus its prune) against
    prune_responses across processes. Without it, a prune could lstat an
    old <job_id>.txt, a worker could then atomically replace that name with
    a fresh response, and the prune's unlink by name would delete the fresh
    one.
    """
    import fcntl

    fcntl.flock(dfd, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(dfd, fcntl.LOCK_UN)


def prune_responses(
    older_than_sec: float, *, now: float | None = None, dry_run: bool = False
) -> int:
    """Remove saved responses older than older_than_sec; return the count.

    The scoped purge behind `worker purge --folders qwen-responses`: the
    per-write pruning in _persist_response runs only when a new response is
    written, so an idle worker otherwise keeps its responses indefinitely.
    responses/ is opened once with O_NOFOLLOW (see
    _open_existing_private_dir) and is never created: when it is absent this
    returns 0. A symlink or foreign-owned directory there raises OSError and
    nothing is removed. Removal follows _prune_response_entries with no
    count cap and no kept name, under _responses_lock. dry_run returns the
    count that would be removed and changes nothing: no unlink, and no
    chmod of responses/ (the same type, owner and symlink checks apply).
    """
    cutoff = (time.time() if now is None else now) - older_than_sec
    try:
        dfd = jobfiles._open_existing_private_dir(jobfiles._response_dir(), repair_mode=not dry_run)
    except FileNotFoundError:
        return 0
    try:
        with _responses_lock(dfd):
            if dry_run:
                return len(_expired_response_names(dfd, cutoff))
            return _prune_response_entries(dfd, cutoff)
    finally:
        os.close(dfd)


def _persist_response(job_id: str, response_text: str) -> None:
    """Best-effort: keep the model's response after a post-response failure.

    The outcome string is content-free by contract, which leaves nothing to
    diagnose a rejected answer with, so the response is written - masked,
    capped at MAX_PERSISTED_RESPONSE_BYTES - to response_path_for_job's
    file name. The responses/ directory entry is the boundary: it is opened
    once with O_NOFOLLOW (see _open_private_dir), and the chmod, the 0600
    temp-file creation and the rename all go through that descriptor, so a
    symlink swapped in at responses/ after creation is refused rather than
    followed. Directories above responses/ are not re-validated.

    The write and the prune that follows it run under _responses_lock, so
    a concurrent prune_responses cannot delete the response just written.
    After the write, older responses are pruned through the same
    descriptor (see _prune_response_entries), so retention is bounded by
    THRESHOLDS.response_retention_days and response_retention_max_files.
    Only regular files with a response name are removed; symlinks and other
    entries are left alone. Any failure is logged and swallowed:
    diagnostics must never change the job's outcome.
    """
    try:
        final_name = jobfiles.response_path_for_job(job_id).name
        dfd = jobfiles._open_private_dir(jobfiles._response_dir())
        try:
            head = response_text[: _MASK_INPUT_CHARS + _MASK_MARGIN_CHARS]
            capped = mask_text(head).encode("utf-8")[:MAX_PERSISTED_RESPONSE_BYTES]
            with _responses_lock(dfd):
                jobfiles._replace_file_at(
                    dfd, final_name, capped.decode("utf-8", errors="ignore").encode("utf-8")
                )
                _prune_response_entries(
                    dfd,
                    time.time() - contract.THRESHOLDS.response_retention_days * 86400,
                    max_files=contract.THRESHOLDS.response_retention_max_files,
                    keep=final_name,
                )
        finally:
            os.close(dfd)
    except Exception as exc:  # nosec B110 - diagnostics are best-effort; the job's outcome is already decided
        _log.debug(
            "qwen: could not persist the model response (non-fatal): %s", describe_exception(exc)
        )
