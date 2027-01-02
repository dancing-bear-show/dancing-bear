"""List WhatsApp chat media and plan or perform a copy-only extraction.

ASSUMPTION, unverified against a real database: media rows live in
``ZWAMEDIAITEM`` with ``ZMESSAGE`` (-> ``ZWAMESSAGE.Z_PK``), ``ZMEDIALOCALPATH``
and an optional ``ZFILESIZE``; the path is relative to a media root (default:
the ``Message/`` directory beside ChatStorage.sqlite). The schema is detected at runtime
and a mismatch is a usage error, never a crash. Names are the constants below.

The database is opened read-only and media files are only read; the single
writing function is ``extract_attachments`` (create-only, mode 0600). It pins the
media root and destination as directory descriptors, opens every source
component without following symlinks, streams in bounded chunks and publishes a
completed temp file, so a path swapped after planning is refused, never followed.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sqlite3
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.cli_errors import UsageError
from core.fileutil import NoClobberRaceLost, publish_once, safe_basename
from whatsapp.common import SENDER_ME, SENDER_THEM, utc_iso
from whatsapp.search import default_media_root, open_readonly, resolve_db_path
from whatsapp.threads import ChatRef, resolve_chat
from whatsapp.timewindow import TimeWindow

MEDIA_TABLE: str = "ZWAMEDIAITEM"  # ASSUMPTION, unverified
MEDIA_MESSAGE_COL: str = "ZMESSAGE"  # ASSUMPTION
MEDIA_PATH_COL: str = "ZMEDIALOCALPATH"  # ASSUMPTION
MEDIA_SIZE_COL: str = "ZFILESIZE"  # ASSUMPTION, optional

ATTACHMENT_HEADERS: list[str] = ["message_id", "ts", "sender", "local_path", "status", "size"]
EXTRACT_HEADERS: list[str] = ["message_id", "source", "dest", "status"]
DEFAULT_ATTACHMENT_LIMIT: int = 500

STATUS_PRESENT = "present"
STATUS_MISSING = "missing"
STATUS_OUTSIDE_ROOT = "outside-root"
STATUS_ABSOLUTE_PATH = "absolute-path"
STATUS_NO_PATH = "no-path"


@dataclass(frozen=True)
class MediaSchema:
    """What the detected media table offers beyond the required columns."""

    has_size: bool


@dataclass(frozen=True)
class AttachmentRow:
    """One media row; status is present|missing|outside-root|absolute-path|no-path."""

    message_id: int
    ts: str
    sender: str
    local_path: str
    status: str
    size: int | None


@dataclass(frozen=True)
class ExtractRow:
    """One planned or performed copy.

    Status: planned|copied|exists|skipped-missing|skipped-outside-root|
    skipped-absolute-path|refused-escape|failed.
    """

    message_id: int
    source: str
    dest: str
    status: str


@dataclass(frozen=True)
class AttachmentsRequest:
    """Parameters for listing (and optionally extracting) a chat's media."""

    chat: str
    window: TimeWindow
    db_path: str | None = None
    media_root: str | None = None
    extract_to: str | None = None
    apply: bool = False
    limit: int = DEFAULT_ATTACHMENT_LIMIT


@dataclass(frozen=True)
class AttachmentsOutcome:
    """Listing plus the extraction plan/result (None when no ``--extract-to``).

    ``truncated`` is True when more media rows matched than ``limit`` returned.
    """

    rows: tuple[AttachmentRow, ...]
    extraction: tuple[ExtractRow, ...] | None
    applied: bool
    truncated: bool = False


_SKIP_STATUS = {
    STATUS_MISSING: "skipped-missing",
    STATUS_OUTSIDE_ROOT: "skipped-outside-root",
    STATUS_ABSOLUTE_PATH: "skipped-absolute-path",
}
_REFUSED_STATUSES = frozenset({STATUS_ABSOLUTE_PATH, STATUS_OUTSIDE_ROOT})


def detect_media_schema(conn: sqlite3.Connection) -> MediaSchema:
    """Confirm the assumed media table/columns exist; UsageError when they do not."""
    # Safe: MEDIA_TABLE is a module constant, never user input
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({MEDIA_TABLE})")}  # nosec B608
    required = {MEDIA_MESSAGE_COL, MEDIA_PATH_COL}
    if not columns or not required <= columns:
        raise UsageError(
            f"this database has no media table {MEDIA_TABLE} with columns "
            f"{', '.join(sorted(required))}; attachments assumes this schema, see README"
        )
    return MediaSchema(has_size=MEDIA_SIZE_COL in columns)


def resolve_media_path(media_root: Path, local_path: str) -> tuple[Path | None, str]:
    """Classify ``local_path``: (resolved file, 'present') or (None, status).

    An absolute value is 'absolute-path' (joining it would discard the root).
    A path resolving outside the root (``../``, escaping symlink) is
    'outside-root'; a missing file is 'missing'.
    """
    if os.path.isabs(local_path):
        return None, STATUS_ABSOLUTE_PATH
    if "\x00" in local_path:
        return None, STATUS_OUTSIDE_ROOT
    try:
        root = media_root.resolve()
        joined = media_root / local_path
        try:
            # strict: Python >= 3.13 no longer raises for ENAMETOOLONG or a
            # symlink loop in a non-strict resolve, so only strict reports them.
            candidate = joined.resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError):
            # Absent target: still outside-root if a symlink leads out of the root.
            if not joined.resolve().is_relative_to(root):
                return None, STATUS_OUTSIDE_ROOT
            return None, STATUS_MISSING
        if not candidate.is_relative_to(root):
            return None, STATUS_OUTSIDE_ROOT
        if not candidate.is_file():
            return None, STATUS_MISSING
    except (OSError, RuntimeError):
        # Overlong component (ENAMETOOLONG) or symlink loop: one hostile row
        # must not abort the listing; treat it as unresolvable under the root.
        return None, STATUS_OUTSIDE_ROOT
    return candidate, STATUS_PRESENT


def _nearest_existing(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def _is_media_root(candidate: Path, media_root: Path) -> bool:
    try:
        return os.path.samefile(candidate, media_root)
    except OSError:  # nosec B110 - media root absent or unreadable: cannot be this directory
        return False


def resolve_extract_dir(extract_to: str, media_root: Path) -> Path:
    """The resolved extraction directory; creates nothing.

    UsageError when it is a file, or equal to / inside the media root. Inside-ness
    is decided by identity (``os.path.samefile`` over the nearest existing
    ancestor and its parents), because ``resolve()`` does not fold case on
    case-insensitive filesystems.
    """
    dest = Path(os.path.expanduser(extract_to))
    if dest.exists() and not dest.is_dir():
        raise UsageError(f"--extract-to is not a directory: {dest}")
    resolved = dest.resolve()
    root = media_root.resolve()
    if resolved.is_relative_to(root):
        raise UsageError(f"--extract-to must be outside the media root: {dest}")
    ancestor = _nearest_existing(resolved)
    for candidate in (ancestor, *ancestor.parents):
        if _is_media_root(candidate, media_root):
            raise UsageError(f"--extract-to must be outside the media root: {dest}")
    return resolved


def _plan_row(row: AttachmentRow, media_root: Path, dest_dir: Path) -> ExtractRow | None:
    """The plan entry for one listed row; None when there is nothing to copy."""
    if row.status == STATUS_NO_PATH:
        return None
    if row.status in _SKIP_STATUS:
        return ExtractRow(row.message_id, row.local_path, "", _SKIP_STATUS[row.status])
    source, status = resolve_media_path(media_root, row.local_path)
    if source is None:
        return ExtractRow(row.message_id, row.local_path, "", _SKIP_STATUS.get(status, status))
    name = (
        f"{row.message_id}_{safe_basename(row.local_path, fallback=f'attachment-{row.message_id}')}"
    )
    dest = dest_dir / name
    if dest.resolve().parent != dest_dir.resolve():
        return ExtractRow(row.message_id, str(source), "", "refused-escape")
    return ExtractRow(
        row.message_id, str(source), str(dest), "exists" if os.path.lexists(dest) else "planned"
    )


def plan_extraction(
    rows: Sequence[AttachmentRow], media_root: Path, dest_dir: Path
) -> list[ExtractRow]:
    """Plan one copy per listed row. Performs no filesystem writes."""
    plan = (_plan_row(row, media_root, dest_dir) for row in rows)
    return [entry for entry in plan if entry is not None]


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK  # NONBLOCK: a FIFO must not hang open
_REFUSED_ERRNOS = frozenset({errno.ELOOP, errno.ENOTDIR})


def _open_dir_nofollow(path: Path, *, create: bool = False) -> int:
    """Descriptor for the directory ``path``, refusing a symlink in any component.

    ``path`` must already be resolved; each component is opened relative to its
    parent's descriptor with ``O_NOFOLLOW``, so a component swapped for a symlink
    after validation raises OSError(ELOOP) instead of redirecting the walk. With
    ``create``, a missing component is made with ``mkdir`` relative to that same
    descriptor, and only after opening it failed with ENOENT, so nothing is ever
    created through a symlink and an existing component costs no mkdir.
    """
    fd = os.open(path.anchor or os.sep, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                # A concurrent creator may win between the open and the mkdir;
                # its directory is reopened (still O_NOFOLLOW) like any other.
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_source(root_fd: int, rel: Path) -> int:
    """Open the regular file ``rel`` under the pinned ``root_fd``; symlinks and ``..`` are refused."""
    parts = rel.parts
    if not parts or ".." in parts:
        raise OSError(errno.ELOOP, "unsafe media path")
    cur = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, _DIR_FLAGS, dir_fd=cur)
            os.close(cur)
            cur = child
        fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=cur)
    finally:
        os.close(cur)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.ELOOP, "media path is not a regular file")
    return fd


def _copy_one(
    entry: ExtractRow, root: Path, root_fd: int, dest_dir: Path, dest_fd: int
) -> ExtractRow:
    """Copy ``entry.source`` to ``entry.dest`` create-only; never raises on per-file errors."""
    dest = Path(entry.dest)
    if dest.parent != dest_dir:
        return ExtractRow(entry.message_id, entry.source, "", "refused-escape")
    try:
        src_fd = _open_source(root_fd, Path(entry.source).relative_to(root))
    except ValueError:  # source is not under the media root
        return ExtractRow(entry.message_id, entry.source, "", "refused-escape")
    except OSError as exc:
        status = "refused-escape" if exc.errno in _REFUSED_ERRNOS else "failed"
        return ExtractRow(
            entry.message_id, entry.source, "" if status != "failed" else entry.dest, status
        )
    try:
        with os.fdopen(src_fd, "rb") as source:
            publish_once(dest.name, source, dir_fd=dest_fd)
    except FileExistsError:
        return ExtractRow(entry.message_id, entry.source, entry.dest, "exists")
    except (OSError, NoClobberRaceLost):  # race lost: the rival's file is left untouched
        return ExtractRow(entry.message_id, entry.source, entry.dest, "failed")
    return ExtractRow(entry.message_id, entry.source, entry.dest, "copied")


def _fail_planned(plan: Sequence[ExtractRow], status: str) -> list[ExtractRow]:
    return [
        ExtractRow(e.message_id, e.source, "", status) if e.status == "planned" else e for e in plan
    ]


def extract_attachments(
    plan: Sequence[ExtractRow], dest_dir: Path, media_root: Path
) -> list[ExtractRow]:
    """Perform the planned copies (the only writer). Non-planned rows pass through.

    ``dest_dir`` is the validated, resolved directory from ``resolve_extract_dir``.
    If it or the media root is no longer a plain directory path (a component was
    replaced by a symlink), every planned row is refused.
    """
    if not any(entry.status == "planned" for entry in plan):
        return list(plan)
    root = media_root.resolve()
    try:
        root_fd = _open_dir_nofollow(root)  # first: a failure here creates nothing
    except OSError:
        return _fail_planned(plan, "failed")
    try:
        try:
            dest_fd = _open_dir_nofollow(dest_dir, create=True)
        except OSError as exc:
            return _fail_planned(
                plan, "refused-escape" if exc.errno in _REFUSED_ERRNOS else "failed"
            )
        try:
            return [
                _copy_one(entry, root, root_fd, dest_dir, dest_fd)
                if entry.status == "planned"
                else entry
                for entry in plan
            ]
        finally:
            os.close(dest_fd)
    finally:
        os.close(root_fd)


def _query_rows(
    conn: sqlite3.Connection, chat: ChatRef, window: TimeWindow, schema: MediaSchema, limit: int
) -> list[tuple[Any, ...]]:
    conds, params = window.sql_conditions("m.ZMESSAGEDATE")
    where = " AND ".join(["m.ZCHATSESSION = ?", *conds])
    size_expr = f"a.{MEDIA_SIZE_COL}" if schema.has_size else "NULL"
    # Safe: identifiers come from module constants confirmed by detect_media_schema;
    # values are ? placeholders
    sql = (
        "SELECT m.Z_PK, m.ZMESSAGEDATE, m.ZISFROMME, "  # nosec B608
        f"a.{MEDIA_PATH_COL}, {size_expr} "
        f"FROM ZWAMESSAGE m JOIN {MEDIA_TABLE} a ON a.{MEDIA_MESSAGE_COL} = m.Z_PK "
        f"WHERE {where} ORDER BY m.ZMESSAGEDATE ASC, m.Z_PK ASC LIMIT ?"
    )
    # one extra row tells the caller whether the limit cut the listing short
    return conn.execute(sql, [chat.chat_id, *params, int(limit) + 1]).fetchall()


def _attachment_row(raw: tuple[Any, ...], chat: ChatRef, media_root: Path) -> AttachmentRow:
    pk, date, from_me, local_path, size = raw
    path_text = str(local_path or "")
    status = STATUS_NO_PATH if not path_text else resolve_media_path(media_root, path_text)[1]
    return AttachmentRow(
        message_id=int(pk),
        ts=utc_iso(date),
        sender=SENDER_ME if from_me == 1 else (chat.name or SENDER_THEM),
        local_path=path_text,
        status=status,
        size=int(size) if isinstance(size, (int, float)) else None,
    )


ALL_REFUSED_NOTE = (
    "note: every media path is absolute or outside the media root; "
    "the relative-path assumption may be wrong (see README)"
)


def all_media_refused(rows: Sequence[AttachmentRow]) -> bool:
    """True when there are rows and every one is an absolute or out-of-root path."""
    return bool(rows) and all(row.status in _REFUSED_STATUSES for row in rows)


def _media_root_for(request: AttachmentsRequest, db_path: str) -> Path:
    if request.media_root:
        return Path(os.path.expanduser(request.media_root))
    return Path(default_media_root(db_path))


def run_attachments(request: AttachmentsRequest) -> AttachmentsOutcome:
    """List the chat's media; with ``extract_to`` plan (and with ``apply`` perform) a copy."""
    db_path = resolve_db_path(request.db_path)
    media_root = _media_root_for(request, db_path)
    with open_readonly(db_path) as conn:
        chat = resolve_chat(conn, request.chat)
        schema = detect_media_schema(conn)
        raw_rows = _query_rows(conn, chat, request.window, schema, request.limit)
    truncated = len(raw_rows) > request.limit
    rows = tuple(_attachment_row(raw, chat, media_root) for raw in raw_rows[: request.limit])
    if request.extract_to is None:
        return AttachmentsOutcome(rows=rows, extraction=None, applied=False, truncated=truncated)
    dest_dir = resolve_extract_dir(request.extract_to, media_root)
    plan = plan_extraction(rows, media_root, dest_dir)
    if request.apply:
        done = tuple(extract_attachments(plan, dest_dir, media_root))
        return AttachmentsOutcome(rows, done, True, truncated)
    return AttachmentsOutcome(rows=rows, extraction=tuple(plan), applied=False, truncated=truncated)
