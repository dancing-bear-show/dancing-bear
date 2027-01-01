"""Export one WhatsApp chat to md/json/csv under ``output_dir("whatsapp")/exports``.

Read-only on the database. Files are created with mode 0600 and, without
``overwrite``, never replace an existing file; a failed write leaves no partial
file at the destination. CSV cells that start with ``= + - @`` are prefixed
with ``'`` so a spreadsheet does not evaluate message text.
"""

from __future__ import annotations

import csv
import io
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from core.cli_errors import UsageError
from core.cli_output import csv_safe_rows, normalize_for_output
from core.fileutil import (
    NoClobberRaceLost,
    SymlinkDestinationError,
    atomic_write_text,
    publish_once,
)
from core.paths import output_dir
from core.text_utils import slugify
from whatsapp.search import open_readonly, resolve_db_path
from whatsapp.threads import ChatRef, TranscriptRow, load_messages, resolve_chat
from whatsapp.timewindow import TimeWindow

EXPORT_FORMATS: tuple[str, ...] = ("md", "json", "csv")
DEFAULT_EXPORT_LIMIT: int = 100000

_DOMAIN = "whatsapp"
_EXPORT_SUBDIR = "exports"
_SLUG_MAX = 40
_SLUG_FALLBACK = "chat"
_CSV_FIELDS = ["message_id", "ts", "sender", "text"]


@dataclass(frozen=True)
class ExportRequest:
    """Parameters for one chat export."""

    chat: str
    window: TimeWindow
    fmt: str = "md"
    db_path: str | None = None
    out_dir: str | None = None
    limit: int = DEFAULT_EXPORT_LIMIT
    overwrite: bool = False
    dry_run: bool = False


@dataclass(frozen=True)
class ExportResult:
    """Outcome of an export; ``written`` is False for a dry run.

    ``exists`` is True when the destination was already there, so a dry run can
    report that a real run would need ``--overwrite``.
    """

    path: str
    chat_id: int
    chat: str
    fmt: str
    messages: int
    truncated: bool
    written: bool
    bytes: int
    exists: bool = False


def export_filename(chat: ChatRef, window: TimeWindow, fmt: str) -> str:
    """``<slug>_<chat_id>_<window label>.<fmt>``; the id keeps names collision-free."""
    slug = slugify(chat.name, sep="_")[:_SLUG_MAX] or _SLUG_FALLBACK
    return f"{slug}_{chat.chat_id}_{window.label()}.{fmt}"


def _flat(text: str) -> str:
    """Indent continuation lines so a multi-line message stays inside its list item."""
    return text.replace("\r\n", "\n").replace("\n", "\n  ")


def render_markdown(chat: ChatRef, rows: Sequence[TranscriptRow], window: TimeWindow) -> str:
    """Markdown transcript with a small header; timestamps are UTC."""
    lines = [
        f"# {chat.name or chat.chat_id}",
        "",
        f"- Window (UTC): {window.since_iso or '-'} .. {window.until_iso or '-'}",
        f"- Messages: {len(rows)}",
        "",
    ]
    lines.extend(f"- {r.ts} **{r.sender}**: {_flat(r.text)}" for r in rows)
    return "\n".join(lines) + "\n"


def render_csv(rows: Sequence[TranscriptRow]) -> str:
    """CSV with a header row (valid and header-only for an empty chat).

    Message text and sender names are untrusted: cells starting with ``= + - @``
    get a leading ``'`` so a spreadsheet does not evaluate them.
    """
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(csv_safe_rows(normalize_for_output(list(rows))))
    return buf.getvalue()


def render_json(rows: Sequence[TranscriptRow]) -> str:
    """JSON array of transcript rows (``[]`` for an empty chat)."""
    return json.dumps(normalize_for_output(list(rows)), ensure_ascii=False, indent=2) + "\n"


def _render(fmt: str, chat: ChatRef, rows: Sequence[TranscriptRow], window: TimeWindow) -> str:
    if fmt == "json":
        return render_json(rows)
    if fmt == "csv":
        return render_csv(rows)
    return render_markdown(chat, rows, window)


def _write_export(dest: Path, text: str, *, overwrite: bool) -> None:
    """Create ``dest`` (0600), complete or not at all; only ``overwrite`` may replace a file."""
    if overwrite:
        try:
            atomic_write_text(
                dest, text, refuse_symlink=True, new_file_mode=0o600, keep_existing_mode=False
            )
        except SymlinkDestinationError as exc:
            raise UsageError(f"refusing to write through symlink: {dest}") from exc
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        publish_once(dest, text)
    except FileExistsError as exc:
        raise UsageError(f"export exists: {dest} (use --overwrite)") from exc
    except NoClobberRaceLost as exc:
        raise UsageError(f"export {dest} was replaced concurrently; re-run") from exc


def run_export(request: ExportRequest) -> ExportResult:
    """Load the chat, render it and write it (unless ``dry_run``)."""
    if request.fmt not in EXPORT_FORMATS:
        raise UsageError(
            f"unsupported format {request.fmt!r}; use one of {', '.join(EXPORT_FORMATS)}"
        )
    with open_readonly(resolve_db_path(request.db_path)) as conn:
        chat = resolve_chat(conn, request.chat)
        rows, truncated = load_messages(conn, chat, request.window, request.limit)
    text = _render(request.fmt, chat, rows, request.window)
    dest = (
        output_dir(_DOMAIN, request.out_dir)
        / _EXPORT_SUBDIR
        / export_filename(chat, request.window, request.fmt)
    )
    exists = os.path.lexists(dest)
    if exists and not request.overwrite and not request.dry_run:
        raise UsageError(f"export exists: {dest} (use --overwrite)")
    if not request.dry_run:
        _write_export(dest, text, overwrite=request.overwrite)
    return ExportResult(
        path=str(dest),
        chat_id=chat.chat_id,
        chat=chat.name,
        fmt=request.fmt,
        messages=len(rows),
        truncated=truncated,
        written=not request.dry_run,
        bytes=len(text.encode("utf-8")),
        exists=exists,
    )
