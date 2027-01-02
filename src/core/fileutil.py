"""File utilities: atomic JSON writes and safe JSON reads."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import secrets
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, BinaryIO

from core.cli_errors import CLIError, ExitCode
from core.pathguard import require_path

_HASH_CHUNK = 1 << 16
_COPY_CHUNK = 1 << 20

__all__ = [
    "atomic_copy",
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_text",
    "SymlinkDestinationError",
    "file_sha256",
    "NoClobberRaceLost",
    "find_rotated_files",
    "iter_jsonl_file",
    "iter_rotated_jsonl",
    "load_json_object",
    "load_json_or_exit",
    "links_unsupported",
    "publish_once",
    "publish_temp",
    "safe_basename",
    "safe_load_json",
    "write_once",
]


def atomic_write_json(
    path: str | Path,
    data: dict[str, Any] | list[Any],
    *,
    indent: int | None = 2,
) -> None:
    """Write JSON atomically via unique temp file + rename; the result is always 0600.

    An existing file is narrowed to 0600 rather than keeping its mode, so a
    token or queue record never stays readable by other accounts.
    """
    atomic_write_text(
        path,
        json.dumps(data, indent=indent, ensure_ascii=False),
        new_file_mode=0o600,
        keep_existing_mode=False,
    )


class SymlinkDestinationError(OSError):
    """Raised when a write is asked to refuse a symlink and the target is one."""


def _current_umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


def _existing_file_mode(path: Path, *, refuse_symlink: bool) -> int | None:
    """Permission bits of a regular file at ``path``; None when absent or replaceable."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        if refuse_symlink:
            raise SymlinkDestinationError(f"refusing to write through symlink: {path}")
        return None
    if not stat.S_ISREG(st.st_mode):
        raise IsADirectoryError(f"destination is not a regular file: {path}")
    return stat.S_IMODE(st.st_mode)


def atomic_write_bytes(
    path: str | Path,
    data: bytes,
    *,
    refuse_symlink: bool = False,
    new_file_mode: int = 0o666,
    keep_existing_mode: bool = True,
    fsync: bool = False,
) -> None:
    """Write ``data`` atomically via a uniquely named temp file + rename.

    Overwriting a regular file keeps its permission bits; a new file gets
    ``new_file_mode & ~umask``. With ``keep_existing_mode=False`` every write
    gets ``new_file_mode & ~umask``, narrowing an existing file. ``fsync``
    flushes the temp file to disk before the rename. A symlink at ``path`` is
    replaced by a regular file, never written through — or refused with
    ``SymlinkDestinationError`` when ``refuse_symlink`` is set. On failure the
    temp file is removed and the previous content of ``path`` is left untouched.
    """
    path = require_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = _existing_file_mode(path, refuse_symlink=refuse_symlink)
    if mode is None or not keep_existing_mode:
        mode = new_file_mode & ~_current_umask()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(data)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def atomic_write_text(
    path: str | Path,
    text: str,
    *,
    refuse_symlink: bool = False,
    new_file_mode: int = 0o666,
    keep_existing_mode: bool = True,
    fsync: bool = False,
) -> None:
    """Write ``text`` (UTF-8) atomically; see ``atomic_write_bytes`` for semantics."""
    atomic_write_bytes(
        path,
        text.encode("utf-8"),
        refuse_symlink=refuse_symlink,
        new_file_mode=new_file_mode,
        keep_existing_mode=keep_existing_mode,
        fsync=fsync,
    )


def atomic_copy(src: str | Path, dest: str | Path) -> None:
    """Copy ``src`` bytes to ``dest`` atomically; ``dest`` keeps its existing mode."""
    atomic_write_bytes(dest, Path(src).read_bytes())


def file_sha256(path: str | Path) -> str:
    """Hex SHA-256 of the file's bytes, read in 64 KiB chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def write_once(path: str | Path, data: str | bytes) -> None:
    """Write to path only if it does not exist; raises FileExistsError if it does."""
    path = Path(path)
    if isinstance(data, str):
        data = data.encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        view = memoryview(data)
        while view:
            # os.write may write fewer bytes than asked; loop so the file is never truncated
            view = view[os.write(fd, view) :]
    finally:
        os.close(fd)


def _source_chunks(source: str | bytes | BinaryIO) -> Iterator[bytes]:
    if isinstance(source, str):
        yield source.encode("utf-8")
    elif isinstance(source, bytes):
        yield source
    else:
        while chunk := source.read(_COPY_CHUNK):
            yield chunk


# errno values link(2) returns when the filesystem cannot hard-link at all.
# Only these select the check-then-replace fallback of publish_temp; any other
# link failure (EIO, EACCES, ENOSPC, EMLINK, ...) re-raises, because treating
# a transient or permission error as "no links" would give up the atomic
# no-clobber publish on a filesystem that supports it.
# - EPERM: Linux's "filesystem does not support hard links" (vfat/exFAT, some
#   FUSE/SMB mounts). link(2) reports a denied directory write as EACCES, not
#   EPERM; if another EPERM cause (directory source, immutable file,
#   protected_hardlinks) ever arose, the fallback is still safe: it only
#   renames our own just-written temp file.
# - ENOTSUP / EOPNOTSUPP: macOS and FUSE "operation not supported" (the two
#   are distinct values on macOS, equal on Linux).
# - ENOSYS: a FUSE filesystem that does not implement link at all.
# - EXDEV: cross-device; cannot happen for a same-directory temp, but it is a
#   "no link possible here" condition, not a transient one.
_LINK_UNSUPPORTED_ERRNOS: frozenset[int] = frozenset(
    {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EXDEV}
)


def links_unsupported(exc: OSError) -> bool:
    """True if ``exc`` from ``os.link`` means hard links are unavailable here."""
    return exc.errno in _LINK_UNSUPPORTED_ERRNOS


class NoClobberRaceLost(Exception):
    """The no-hardlink fallback of ``publish_temp`` cannot rule out an overwrite.

    Without hard links no single syscall both refuses to replace an existing
    destination and never exposes a partly written one. The fallback therefore
    checks the destination, renames the finished temp file over it, and re-reads
    the result; this is raised when the re-read does not match what was just
    written, meaning a rival landed a write in the gap. The caller must not
    assume it published.
    """


def _lexists(path: str, dir_fd: int | None) -> bool:
    try:
        os.lstat(path, dir_fd=dir_fd)
    except FileNotFoundError:
        return False
    return True


def _holds(path: str, dir_fd: int | None, size: int, digest: bytes) -> bool:
    """True if the regular file at ``path`` has exactly ``size`` bytes hashing to ``digest``."""
    try:
        # O_NONBLOCK: a FIFO swapped in by a rival must not hang the open.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return False
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        regular = False
    if not regular:
        os.close(fd)
        return False
    hasher = hashlib.sha256()
    total = 0
    with os.fdopen(fd, "rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            hasher.update(chunk)
            total += len(chunk)
    return total == size and hasher.digest() == digest


def publish_temp(
    tmp: str, target: str, *, size: int, digest: bytes, dir_fd: int | None = None
) -> None:
    """Publish the finished temp file ``tmp`` as ``target`` without replacing anything.

    Hard-links ``tmp`` into place: the link fails with FileExistsError when
    ``target`` exists, including as a symlink. On a filesystem that cannot
    hard-link (``links_unsupported``) it checks that ``target`` is absent,
    renames ``tmp`` over it, and re-reads it against ``size`` and the SHA-256
    ``digest`` of the bytes written. ``NoClobberRaceLost`` means a rival wrote
    ``target`` after the rename; one that created it between the last check and
    the rename is silently overwritten and not detected. The window is narrow
    but cannot be closed without a no-replace rename. After a link, ``tmp`` remains as a second name; the caller removes it.
    With ``dir_fd``, both names are relative to that open directory.
    """
    try:
        os.link(tmp, target, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        return
    except OSError as exc:
        if not links_unsupported(exc):
            raise
    for _ in range(2):  # the second look narrows the window before the rename
        if _lexists(target, dir_fd):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), target)
    os.replace(tmp, target, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    if not _holds(target, dir_fd, size, digest):
        raise NoClobberRaceLost(target)


def publish_once(
    path: str | Path, source: str | bytes | BinaryIO, *, dir_fd: int | None = None
) -> None:
    """Create ``path`` (0600) holding ``source``, complete or not at all; never replace.

    The content goes to a private temp file beside ``path`` (a stream is read in
    bounded chunks), which is then published by ``publish_temp``: a hard link that
    fails with FileExistsError when ``path`` exists (including as a symlink), or,
    where the filesystem cannot hard-link (exFAT/FAT, some SMB mounts), a checked
    rename. Another writer's file is never knowingly overwritten and a failure
    never leaves a partial file at ``path``; ``NoClobberRaceLost`` reports a rival
    that won the narrow no-hardlink window. Only the temp file this call created
    is removed on failure; a process killed mid-copy leaves ``.publish-*.partial``
    behind. With ``dir_fd``, ``path`` is a bare name inside that already-open
    directory.
    """
    target = os.fspath(path)
    tmp = os.path.join(os.path.dirname(target), f".publish-{secrets.token_hex(8)}.partial")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    hasher = hashlib.sha256()
    size = 0
    try:
        try:
            for chunk in _source_chunks(source):
                hasher.update(chunk)
                size += len(chunk)
                view = memoryview(chunk)
                while view:
                    view = view[os.write(fd, view) :]
        finally:
            os.close(fd)
        publish_temp(tmp, target, size=size, digest=hasher.digest(), dir_fd=dir_fd)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dir_fd)


def safe_basename(name: str, fallback: str = "attachment") -> str:
    """Return a safe basename, stripping path separators to prevent path traversal.

    Degenerate results ("", ".", "..") resolve to a directory rather than a file,
    so they fall back to ``fallback``.
    """
    base = os.path.basename(name.replace("\\", "/")).strip()
    if base in ("", ".", ".."):
        return fallback
    return base


def safe_load_json(
    path: str | Path,
    default: Any = None,
) -> Any:
    """Load JSON from path; return default on any error."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # nosec B110 - intentional fallback; caller supplies default
        return default


def load_json_object(path: str | Path) -> dict[str, Any] | None:
    """Load a JSON object from path; None when missing, unreadable, invalid, or not an object.

    Unlike ``safe_load_json(path, default={})``, a file holding valid JSON of
    another type (``null``, ``[]``, a scalar) never reaches the caller, so the
    result is always safe to index as a dict.
    """
    data = safe_load_json(path)
    return data if isinstance(data, dict) else None


def load_json_or_exit(path: str | Path) -> Any:
    """Load JSON from path; raise CLIError so callers decide the exit strategy.

    Raises:
        CLIError: with ExitCode.NOT_FOUND when the file is missing,
                  ExitCode.ERROR for JSON parse or other read failures.
    """
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CLIError(f"File not found: {path}", ExitCode.NOT_FOUND) from exc
    except json.JSONDecodeError as exc:
        raise CLIError(f"Invalid JSON in {path}: {exc}", ExitCode.ERROR) from exc
    except Exception as exc:  # catch-all for unexpected read errors
        raise CLIError(f"Failed to load {path}: {exc}", ExitCode.ERROR) from exc


def find_rotated_files(base_path: Path) -> list[Path]:
    """Return the main JSONL file plus numbered and timestamped rotation files.

    Returns files in a deterministic order: base first, then numbered suffixes
    (.1, .2, …) in sorted order, then stem-dated variants (metrics-2024-01-01.jsonl).
    """
    files: list[Path] = []
    if base_path.exists():
        files.append(base_path)

    filename = base_path.name
    parent = base_path.parent

    for rotated in sorted(
        parent.glob(f"{filename}.*"),
        key=lambda p: int(p.name.removeprefix(f"{filename}."))
        if p.name.removeprefix(f"{filename}.").isdigit()
        else -1,
    ):
        suffix = rotated.name.removeprefix(f"{filename}.")
        if suffix.isdigit():
            files.append(rotated)

    stem = filename.removesuffix(".jsonl")
    for rotated in sorted(parent.glob(f"{stem}-*.jsonl")):
        if rotated != base_path and rotated not in files:
            files.append(rotated)

    return files


_SKIP_LINE = object()  # sentinel: line was blank or an intentionally-swallowed parse error


def _parse_jsonl_line(line: str, *, tolerant: bool) -> Any:
    """Parse one JSONL line, returning _SKIP_LINE for blank or (tolerant) malformed lines."""
    if not line.strip():
        return _SKIP_LINE
    try:
        return json.loads(line)
    except (ValueError, TypeError):
        if not tolerant:
            raise
        return _SKIP_LINE


def iter_jsonl_file(fpath: Path, *, tolerant: bool) -> Iterator[dict[str, Any]]:
    """Yield parsed JSON objects from a single JSONL file.

    Args:
        fpath: Path to the JSONL file.
        tolerant: When True, skip unreadable files and malformed lines silently.
                  When False, raise on any I/O or parse error.
    """
    try:
        f = open(fpath, encoding="utf-8")
    except OSError:
        if tolerant:
            return
        raise
    with f:
        for line in f:
            parsed = _parse_jsonl_line(line, tolerant=tolerant)
            if parsed is not _SKIP_LINE:
                yield parsed


def iter_rotated_jsonl(
    base_path: Path,
    *,
    tolerant: bool = True,
) -> Iterator[dict[str, Any]]:
    """Yield JSON objects from *base_path* and its numbered/timestamped rotation files."""
    for fpath in find_rotated_files(base_path):
        yield from iter_jsonl_file(fpath, tolerant=tolerant)
