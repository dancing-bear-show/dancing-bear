"""Job-scoped file names and the qwen state/output directories.

A job id becomes a file name (deferral state, patch artifact, saved
response), so every job-scoped path is built through ``job_scoped_path``.
The directory seams (``_lock_path``, ``_deferral_dir``, ``_patch_dir``,
``_response_dir``, ``_repo_root``) are looked up through this module at call
time, so tests patch them here.
"""

from __future__ import annotations

import os
import re
import stat
import uuid
from pathlib import Path

from core.paths import repo_root
from worker._helpers import get_worker_state_dir
from worker.qwen.contract import INVALID_JOB_ID_OUTCOME, QwenGuardError

# A job id becomes a file name (deferral state, patch artifact), and
# `worker enqueue --id` accepts any string. Strict allowlist: a leading
# alphanumeric rules out "", ".", ".." and hidden names, and the body admits
# no path separator of any kind.
_SAFE_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def is_safe_job_id(job_id: object) -> bool:
    """True when job_id can be used as a single file-name component."""
    return isinstance(job_id, str) and _SAFE_JOB_ID_RE.fullmatch(job_id) is not None


def _job_file_name(job_id: str, suffix: str) -> str:
    """<job_id><suffix>; raises QwenGuardError(INVALID_JOB_ID_OUTCOME) for an unsafe id."""
    if not is_safe_job_id(job_id):
        raise QwenGuardError(INVALID_JOB_ID_OUTCOME)
    return f"{job_id}{suffix}"


def job_scoped_path(base: Path, job_id: str, suffix: str) -> Path:
    """Return base/<job_id><suffix>, the path every job-scoped read and write uses.

    Raises QwenGuardError(INVALID_JOB_ID_OUTCOME) for an id that fails
    is_safe_job_id, and for a name that is already a symlink - even one
    pointing at another job's file in the same directory, which a
    resolved-parent check alone would admit. The resolved parent must also
    be base itself. A symlink planted after this check is handled by the
    writer: _write_job_file replaces the name rather than following it.
    """
    candidate = base / _job_file_name(job_id, suffix)
    if candidate.is_symlink() or candidate.resolve().parent != base.resolve():
        raise QwenGuardError(INVALID_JOB_ID_OUTCOME)
    return candidate


def _write_job_file(path: Path, text: str) -> None:
    """Write text to a job-scoped path atomically, never through a symlink.

    atomic_write_text stages the bytes in a 0600 temp file in the same
    directory and renames it over path. A rename replaces whatever directory
    entry sits at path - a symlink included - instead of writing into its
    target, so a link planted between job_scoped_path's check and this write
    is swapped out rather than followed, and a reader never sees a
    half-written file.
    """
    from core.fileutil import atomic_write_text

    atomic_write_text(path, text, new_file_mode=0o600, keep_existing_mode=False)


def _repo_root() -> Path:
    return repo_root()


def _lock_path() -> Path:
    return get_worker_state_dir("qwen") / "model.lock"


def _deferral_dir() -> Path:
    return get_worker_state_dir("qwen") / "deferrals"


def _patch_dir() -> Path:
    from core.paths import output_dir

    return output_dir("qwen") / "patches"


def _response_dir() -> Path:
    from core.paths import output_dir

    return output_dir("qwen") / "responses"


def patch_path_for_job(job_id: str) -> Path:
    """Where job_id's patch artifact lives (contract.result_schema.patch_path).

    Shared with bin/qwen --apply so both sides validate the id the same way.
    """
    return job_scoped_path(_patch_dir(), job_id, ".patch")


def response_path_for_job(job_id: str) -> Path:
    """Where a failed job's masked model response is kept for diagnosis."""
    return job_scoped_path(_response_dir(), job_id, ".txt")


def _open_private_dir(directory: Path) -> int:
    """Create directory if absent, then open it as _open_existing_private_dir does."""
    try:
        directory.mkdir(mode=0o700, parents=True)
    except FileExistsError:  # nosec B110 - an existing entry is validated by the open below
        pass
    return _open_existing_private_dir(directory)


def _open_existing_private_dir(directory: Path, *, repair_mode: bool = True) -> int:
    """Open directory once without following a symlink; never create it.

    Returns a descriptor for a directory owned by this user, set to 0700
    through the descriptor unless repair_mode is False (a read-only caller
    such as a dry run). O_NOFOLLOW refuses a symlink at the final
    component, whenever it was planted. Parents above it are not
    re-validated. Raises FileNotFoundError when directory is absent, and
    OSError for a symlink or a directory this user does not own. The caller
    closes the descriptor.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    dfd = os.open(directory, flags)
    try:
        info = os.fstat(dfd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise OSError(f"not a directory owned by this user: {directory}")
        if repair_mode:
            os.fchmod(dfd, 0o700)
    except BaseException:
        os.close(dfd)
        raise
    return dfd


def _replace_file_at(dfd: int, name: str, data: bytes) -> None:
    """Write data to name inside the directory dfd: a 0600 temp file created
    with O_EXCL|O_NOFOLLOW, then renamed over name, both relative to dfd."""
    tmp_name = f".{name}.{uuid.uuid4().hex}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(tmp_name, flags, 0o600, dir_fd=dfd)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        try:
            os.unlink(tmp_name, dir_fd=dfd)
        except OSError:  # nosec B110 - cleanup is best-effort; the original error is re-raised
            pass
        raise
