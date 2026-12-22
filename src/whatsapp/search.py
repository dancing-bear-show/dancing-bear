"""WhatsApp local database helpers (macOS).

Read-only utilities to query the local desktop app database to find
messages by text/contact/time. No external dependencies.

Notes
- Default DB path: ~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite
- Timestamps: Apple epoch seconds (since 2001-01-01). Convert by adding
  978307200 to get Unix epoch seconds.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.cli_errors import NotFoundError
from core.text_utils import truncate_text

APPLE_EPOCH_OFFSET = 978307200  # seconds to add to get Unix epoch


def default_db_path() -> str:
    home = os.path.expanduser("~")
    return os.path.join(
        home,
        "Library",
        "Group Containers",
        "group.net.whatsapp.WhatsApp.shared",
        "ChatStorage.sqlite",
    )


@dataclass
class MessageRow:
    ts: str  # local time, ISO-like
    partner: str
    from_me: int  # 1 or 0
    text: str


@dataclass(frozen=True)
class MessageQuery:
    """Parameters for a WhatsApp message search (excludes db_path)."""

    contains: list[str] | None = None
    match_all: bool = False
    contact: str | None = None
    from_me: bool | None = None
    since_days: int | None = None
    limit: int = 50


def resolve_db_path(db_path: str | None = None) -> str:
    """Expand ``db_path`` (default: the system ChatStorage path) and require it to exist."""
    path = os.path.expanduser(db_path or default_db_path())
    if not os.path.exists(path):
        raise NotFoundError(f"WhatsApp ChatStorage not found: {path}")
    return path


@contextlib.contextmanager
def open_readonly(path: str) -> Iterator[sqlite3.Connection]:
    """Open the database read-only (``mode=ro`` URI) and close it on exit.

    ``Path.as_uri`` percent-encodes the path, so a directory named ``a#b``,
    ``a?b`` or ``a%41`` is opened as itself rather than parsed as URI syntax.
    """
    uri = f"{Path(path).absolute().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        yield conn
    finally:
        conn.close()


def apple_from_datetime(dt: datetime) -> float:
    """Apple-epoch seconds for ``dt``; a naive datetime is treated as UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp() - APPLE_EPOCH_OFFSET


def datetime_from_apple(apple_ts: float) -> datetime:
    """UTC-aware datetime for Apple-epoch seconds."""
    return datetime.fromtimestamp(apple_ts + APPLE_EPOCH_OFFSET, tz=UTC)


def _build_like_clause(column: str, terms: Iterable[str], match_all: bool) -> tuple[str, list[Any]]:
    cleaned = [t.strip().lower() for t in terms if isinstance(t, str) and t.strip()]
    if not cleaned:
        return "", []
    parts = [f"lower({column}) LIKE ?" for _ in cleaned]
    joiner = " AND " if match_all else " OR "
    clause = "(" + joiner.join(parts) + ")"
    params = [f"%{t}%" for t in cleaned]
    return clause, params


def _build_where(
    contains: list[str],
    match_all: bool,
    contact: str | None,
    from_me: bool | None,
    since_days: int | None,
) -> tuple[str, list[Any]]:
    conds: list[str] = ["m.ZTEXT IS NOT NULL"]
    params: list[Any] = []
    # contains
    clause, clause_params = _build_like_clause("m.ZTEXT", contains or [], match_all)
    if clause:
        conds.append(clause)
        params.extend(clause_params)
    # contact display name
    contact_clause, contact_params = _build_like_clause("s.ZPARTNERNAME", [contact or ""], True)
    if contact_clause:
        conds.append(contact_clause)
        params.extend(contact_params)
    # from_me
    if from_me is True:
        conds.append("m.ZISFROMME = 1")
    elif from_me is False:
        conds.append("m.ZISFROMME = 0")
    # since days -> apple epoch cutoff
    if since_days and since_days > 0:
        now = time.time()
        cutoff_unix = now - (since_days * 86400)
        cutoff_apple = int(cutoff_unix - APPLE_EPOCH_OFFSET)
        conds.append("m.ZMESSAGEDATE >= ?")
        params.append(cutoff_apple)
    return " AND ".join(conds), params


def search_messages(
    db_path: str | None = None,
    query: MessageQuery | None = None,
) -> list[MessageRow]:
    """Search WhatsApp messages.

    Args:
        db_path: Path to ChatStorage.sqlite. Defaults to the system default.
        query: Search parameters. Defaults to MessageQuery() (return recent 50 messages).
    """
    q = query or MessageQuery()
    path = resolve_db_path(db_path)
    where, params = _build_where(q.contains or [], q.match_all, q.contact, q.from_me, q.since_days)
    # Safe: where clause from _build_where uses only hardcoded column names
    # and ? placeholders - no user input in SQL string itself
    sql = (
        "SELECT datetime(m.ZMESSAGEDATE+?,'unixepoch','localtime') AS ts, "  # nosec B608
        "s.ZPARTNERNAME, m.ZISFROMME, m.ZTEXT "
        "FROM ZWAMESSAGE m JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION "
        f"WHERE {where} "
        "ORDER BY m.ZMESSAGEDATE DESC "
        "LIMIT ?"
    )
    rows: list[MessageRow] = []
    with open_readonly(path) as conn:
        cur = conn.cursor()
        query_args = [APPLE_EPOCH_OFFSET, *params, int(q.limit)]
        for ts, partner, fromme, text in cur.execute(sql, query_args):
            rows.append(
                MessageRow(
                    ts=str(ts or ""),
                    partner=str(partner or ""),
                    from_me=int(fromme or 0),
                    text=str(text or ""),
                )
            )
    return rows


def format_rows_text(rows: Iterable[MessageRow]) -> str:
    out_lines: list[str] = []
    for r in rows:
        who = "me" if r.from_me == 1 else "them"
        snippet = truncate_text((r.text or "").replace("\n", " "), 140)
        out_lines.append(f"{r.ts}\t{r.partner}\t{who}\t{snippet}")
    return "\n".join(out_lines)


def rows_to_dicts(rows: Iterable[MessageRow]) -> list[dict[str, Any]]:
    return [
        {"ts": r.ts, "partner": r.partner, "from_me": bool(r.from_me), "text": r.text} for r in rows
    ]


def format_rows_json(rows: Iterable[MessageRow], indent: int = 2) -> str:
    return json.dumps(rows_to_dicts(rows), ensure_ascii=False, indent=indent)


# Media files live under <container>/Message/; ZMEDIALOCALPATH is relative to it.
MEDIA_DIR = "Message"


@dataclass(frozen=True)
class MediaRow:
    """One media attachment: Unix timestamp, chat name, absolute file path, title."""

    unix_ts: float
    partner: str
    path: str
    title: str


def default_media_root(db_path: str) -> str:
    return os.path.join(os.path.dirname(db_path), MEDIA_DIR)


def _media_path(root: str, rel: str) -> str | None:
    """Absolute path of a media file; None when ``rel`` would leave ``root``."""
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, rel))
    return full if full.startswith(base + os.sep) else None


def search_media(
    chats: Iterable[str],
    since_unix: float,
    db_path: str | None = None,
    media_root: str | None = None,
) -> list[MediaRow]:
    """Media attachments sent in the named chats (exact name, any case) since ``since_unix``.

    Read-only. Rows whose file is absent, or whose stored path leaves the media
    folder, are dropped.
    """
    names = sorted({c.strip().lower() for c in chats if c.strip()})
    if not names:
        return []
    path = os.path.expanduser(db_path or default_db_path())
    if not os.path.exists(path):
        raise NotFoundError(f"WhatsApp ChatStorage not found: {path}")
    root = media_root or default_media_root(path)
    marks = ",".join("?" for _ in names)
    # Safe: only "?" placeholders are interpolated; values are bound parameters.
    sql = (
        "SELECT m.ZMESSAGEDATE, s.ZPARTNERNAME, i.ZMEDIALOCALPATH, i.ZTITLE "  # nosec B608
        "FROM ZWAMEDIAITEM i JOIN ZWAMESSAGE m ON m.Z_PK = i.ZMESSAGE "
        "JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION "
        f"WHERE i.ZMEDIALOCALPATH IS NOT NULL AND lower(s.ZPARTNERNAME) IN ({marks}) "
        "AND m.ZMESSAGEDATE >= ? ORDER BY m.ZMESSAGEDATE"
    )
    rows: list[MediaRow] = []
    with open_readonly(path) as conn:
        args = [*names, since_unix - APPLE_EPOCH_OFFSET]
        for ts, partner, rel, title in conn.execute(sql, args):
            full = _media_path(root, str(rel))
            if full and os.path.isfile(full):
                rows.append(
                    MediaRow(
                        unix_ts=float(ts) + APPLE_EPOCH_OFFSET,
                        partner=str(partner or ""),
                        path=full,
                        title=str(title or ""),
                    )
                )
    return rows
