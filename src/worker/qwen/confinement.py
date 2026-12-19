"""Input confinement: the allowlist/denylist policy and descriptor-bound reads.

``resolve_input_files`` checks every payload path before anything is opened;
``_read_confined_bytes`` then re-runs the same policy on the descriptor it
actually reads, closing the check-then-open gap.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

from worker.qwen import contract
from worker.qwen.contract import ALLOWLIST_DIRS, DENYLIST_NAMES, DENYLIST_SUFFIXES, QwenGuardError


def _is_denied_name(path: Path) -> bool:
    """Denylist match on the file name, case-insensitively.

    macOS volumes are case-insensitive by default, so Credentials.ini and
    cert.PEM open the same bytes as their lowercase forms.
    """
    name = path.name.casefold()
    if name in DENYLIST_NAMES:
        return True
    if any(name.endswith(suf) for suf in DENYLIST_SUFFIXES):
        return True
    if "token" in name and name.endswith(".json"):
        return True
    if name.startswith(".env"):
        return True
    return False


def _has_git_segment(path: Path) -> bool:
    return any(part.casefold() == ".git" for part in path.parts)


def _is_within_allowlist(resolved: Path, root: Path) -> bool:
    """True when resolved sits under an allowlisted directory INSIDE root.

    Resolving an allowlist directory follows a symlink, so a checkout whose
    src/ points at /sensitive would otherwise move the trust boundary itself
    and admit /sensitive/anything. Both the directory and the file must
    therefore resolve under the resolved repo root.
    """
    real_root = root.resolve()
    if not resolved.is_relative_to(real_root):
        return False
    for allowed in ALLOWLIST_DIRS:
        candidate = (real_root / allowed).resolve()
        if candidate.is_relative_to(real_root) and resolved.is_relative_to(candidate):
            return True
    return False


def _resolve_real_path(raw: str, root: Path) -> Path:
    candidate = Path(raw)
    p = candidate if candidate.is_absolute() else root / candidate
    try:
        return p.resolve()
    except OSError as exc:
        raise QwenGuardError(f"terminal-path-not-allowed: {raw}") from exc


def _check_confined_file_stat(raw: str, real: Path) -> None:
    """Reject a non-regular-file path (e.g. a directory) or one over

    contract.input_confinement.max_file_bytes. max_file_bytes is an
    input_confinement threshold, so its violation is terminal-path-not-allowed,
    not terminal-prompt-too-large — that outcome is reserved for the separate
    assembled-prompt-vs-context-budget check. stat() inspects metadata only
    and never opens file contents.
    """
    try:
        st = real.stat()
    except OSError as exc:
        raise QwenGuardError(f"terminal-path-not-allowed: {raw}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise QwenGuardError(f"terminal-path-not-allowed: {raw}")
    if st.st_size > contract.THRESHOLDS.max_file_bytes:
        raise QwenGuardError(f"terminal-path-not-allowed: {raw}")


def _check_path_policy(raw: str, real: Path, root: Path) -> None:
    """Apply the .git-segment, denylist and allowlist rules to a real path.

    Shared by the pre-open check (on the resolved path) and the post-open
    check (on the path the kernel reports for the opened descriptor), so
    both sides of the open enforce the same policy.
    """
    if _has_git_segment(real) or _is_denied_name(real) or not _is_within_allowlist(real, root):
        raise QwenGuardError(f"terminal-path-not-allowed: {raw}")


def _validate_one_input_file(raw: str, root: Path) -> Path:
    """Resolve and validate a single payload.files entry. See resolve_input_files."""
    real = _resolve_real_path(raw, root)
    _check_path_policy(raw, real, root)
    _check_confined_file_stat(raw, real)
    return real


def resolve_input_files(files: list[str], repo_root: Path) -> list[Path]:
    """Validate and resolve payload.files against the allowlist/denylist.

    Runs BEFORE any file is opened: resolves the real path (following
    symlinks), checks containment against the allowlisted directories,
    rejects denylisted names/suffixes, any path with a .git/ segment, any
    path that is not a regular file (e.g. a directory), and any file over
    contract.input_confinement.max_file_bytes. Raises
    QwenGuardError("terminal-path-not-allowed: <path>") on the first
    violation, before touching any later path in the list.

    This pre-open pass fixes the ordering (a disallowed path is rejected as
    not-allowed even when it does not exist) but cannot by itself stop a
    swap between check and open. _read_confined_bytes closes that gap by
    re-running the same policy on the descriptor it actually reads.

    Duplicates collapse, preserving first-seen order: identical strings
    before anything is resolved, then spellings that resolve to the same
    file (src/a.py and ./src/a.py), so each file is read and prompted once.
    """
    root = repo_root.resolve()
    resolved = [_validate_one_input_file(raw, root) for raw in dict.fromkeys(files)]
    return list(dict.fromkeys(resolved))


def _read_text_no_follow(path: Path) -> str:
    """Read a regular file without following a symlink at its final component.

    job_scoped_path refuses a name that is already a symlink, but a link
    planted between that check and a plain read_text() would still be
    followed. O_NOFOLLOW makes the open itself fail (ELOOP, an OSError) on a
    link, and fstat rejects anything that is not a regular file.
    """
    fd = os.open(str(path), _CONFINED_OPEN_FLAGS)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"not a regular file: {path}")
        with os.fdopen(os.dup(fd), "rb") as fh:
            return fh.read().decode("utf-8")
    finally:
        os.close(fd)


# O_NOFOLLOW: a final-component symlink swapped in after the pre-check fails
# the open. O_NONBLOCK: a FIFO swapped in cannot hang the open (fstat then
# rejects it as not a regular file). O_CLOEXEC: no leak into subprocesses.
_CONFINED_OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


_MAXPATHLEN = 1024


def _fd_real_path(fd: int) -> Path | None:
    """The path the kernel reports for an open descriptor, or None when this
    platform offers no way to ask (the caller then fails closed)."""
    if sys.platform == "darwin":
        import fcntl

        try:
            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(_MAXPATHLEN))
        except OSError:
            return None
        return Path(os.fsdecode(raw.split(b"\0", 1)[0]))
    if sys.platform.startswith("linux"):
        try:
            return Path(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            return None
    return None


def _read_open_confined(fd: int, path: Path, root: Path) -> bytes:
    """Validate THE OPENED FILE (type, size, real location), then read it."""
    denied = QwenGuardError(f"terminal-path-not-allowed: {path}")
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > contract.THRESHOLDS.max_file_bytes:
        raise denied
    real = _fd_real_path(fd)
    if real is None:
        raise denied
    _check_path_policy(str(path), real, root)
    with os.fdopen(os.dup(fd), "rb") as fh:
        data = fh.read(contract.THRESHOLDS.max_file_bytes + 1)
    if len(data) > contract.THRESHOLDS.max_file_bytes:  # grew after the fstat
        raise denied
    return data


def _read_confined_bytes(files: list[Path], root: Path) -> dict[str, bytes]:
    """Read each resolved, pre-checked file, re-validating the descriptor itself.

    resolve_input_files checked each path before anything was opened, but a
    path can be swapped (symlink, directory, FIFO) between that check and
    an open by name. So each file is opened exactly once, and every check -
    regular file, size cap, and the allowlist/denylist containment against
    the kernel's own path for the descriptor - runs on that descriptor, and
    the bytes come from the same descriptor. Anything that fails is
    terminal-path-not-allowed; so is a platform with no way to recover a
    descriptor's path.
    """
    contents: dict[str, bytes] = {}
    for f in files:
        try:
            fd = os.open(str(f), _CONFINED_OPEN_FLAGS)
        except OSError as exc:
            raise QwenGuardError(f"terminal-path-not-allowed: {f}") from exc
        try:
            contents[str(f)] = _read_open_confined(fd, f, root)
        except OSError as exc:
            raise QwenGuardError(f"terminal-path-not-allowed: {f}") from exc
        finally:
            os.close(fd)
    return contents


def _prompt_files(contents: dict[str, bytes], root: Path) -> dict[str, str]:
    """Decode each confined read, keyed by its path relative to root in
    POSIX form. The prompt labels files this way and edit blocks must name
    them this way, so the absolute root never reaches the model.

    Raises QwenGuardError("terminal-binary-input: <rel-path>") for a file
    containing a NUL byte - git's own binary test, and valid UTF-8 can
    still carry one - and QwenGuardError("terminal-not-utf8: <rel-path>")
    for bytes that are not valid UTF-8, so binary and non-UTF-8 files are
    rejected before the model is called rather than given a text patch.
    """
    result: dict[str, str] = {}
    for path, data in contents.items():
        rel = Path(path).relative_to(root).as_posix()
        if b"\x00" in data:
            raise QwenGuardError(f"terminal-binary-input: {rel}")
        try:
            result[rel] = data.decode("utf-8")
        except UnicodeDecodeError as err:
            raise QwenGuardError(f"terminal-not-utf8: {rel}") from err
    return result
