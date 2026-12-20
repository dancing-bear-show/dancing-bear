"""WhatsApp chat listing, chat resolution and bounded transcript loading.

Read-only. Shared by export and summarize. All timestamps are UTC
(``YYYY-MM-DDTHH:MM:SSZ``), unlike ``search`` which prints local time.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from core.cli_errors import NotFoundError, UsageError
from whatsapp.search import datetime_from_apple, open_readonly, resolve_db_path
from whatsapp.timewindow import ISO_FMT, TimeWindow

THREAD_HEADERS: list[str] = ["chat_id", "name", "messages", "last_activity"]

_MAX_CANDIDATES = 10
SENDER_ME = "me"
SENDER_THEM = "them"


@dataclass(frozen=True)
class ChatRef:
    """A resolved chat session."""

    chat_id: int
    name: str


@dataclass(frozen=True)
class ThreadRow:
    """One row of the chat listing."""

    chat_id: int
    name: str
    messages: int
    last_activity: str


@dataclass(frozen=True)
class TranscriptRow:
    """One message in a transcript; ``ts`` is UTC ``YYYY-MM-DDTHH:MM:SSZ``."""

    message_id: int
    ts: str
    sender: str
    text: str


def utc_iso(apple_ts: float | None) -> str:
    """UTC ISO string for an Apple-epoch value; empty when the value is missing."""
    if apple_ts is None:
        return ""
    return datetime_from_apple(float(apple_ts)).strftime(ISO_FMT)


def list_threads(db_path: str | None = None, *, limit: int = 50) -> list[ThreadRow]:
    """Chats ordered by latest activity, with text-message counts; at most ``limit`` rows.

    Media-only rows (``ZTEXT`` NULL) are excluded, matching export and summarize.
    """
    if limit < 1:
        raise UsageError("--limit must be >= 1")
    sql = (
        "SELECT s.Z_PK, s.ZPARTNERNAME, COUNT(m.Z_PK), MAX(m.ZMESSAGEDATE) "
        "FROM ZWACHATSESSION s LEFT JOIN ZWAMESSAGE m "
        "ON m.ZCHATSESSION = s.Z_PK AND m.ZTEXT IS NOT NULL "
        "GROUP BY s.Z_PK, s.ZPARTNERNAME "
        "ORDER BY MAX(m.ZMESSAGEDATE) DESC, s.Z_PK ASC LIMIT ?"
    )
    with open_readonly(resolve_db_path(db_path)) as conn:
        fetched = conn.execute(sql, (int(limit),)).fetchall()
    return [
        ThreadRow(
            chat_id=int(pk),
            name=str(name or ""),
            messages=int(count or 0),
            last_activity=utc_iso(last),
        )
        for pk, name, count, last in fetched
    ]


def run_threads(db_path: str | None = None, *, limit: int = 50) -> list[ThreadRow]:
    """Pipeline entry for ``threads``; delegates to list_threads."""
    return list_threads(db_path, limit=limit)


def _candidates_text(matches: list[tuple[int, str]]) -> str:
    shown = [f"{pk}: {name}" for pk, name in matches[:_MAX_CANDIDATES]]
    extra = len(matches) - len(shown)
    suffix = f" (+{extra} more)" if extra > 0 else ""
    return "; ".join(shown) + suffix


def _single_match(chat: str, matches: list[tuple[int, str]]) -> ChatRef | None:
    """The sole match as a ChatRef, None when there are none; UsageError for several."""
    if not matches:
        return None
    if len(matches) > 1:
        raise UsageError(
            f"chat {chat!r} is ambiguous; use --chat <id>: {_candidates_text(matches)}"
        )
    pk, name = matches[0]
    return ChatRef(chat_id=pk, name=name)


def resolve_chat(conn: sqlite3.Connection, chat: str) -> ChatRef:
    """Resolve ``chat`` to exactly one session.

    An all-digit value matches ``Z_PK`` first. Otherwise a case-insensitive
    exact name, then a case-insensitive substring. Matching uses ``casefold``
    in Python (SQLite ``lower()`` folds ASCII only) and no LIKE wildcards.
    Raises UsageError for a blank or ambiguous value, NotFoundError for none.
    """
    needle = (chat or "").strip()
    if not needle:
        raise UsageError("--chat must not be blank")
    sessions = [
        (int(pk), str(name or ""))
        for pk, name in conn.execute("SELECT Z_PK, ZPARTNERNAME FROM ZWACHATSESSION")
    ]
    if needle.isdigit():
        by_id = [(pk, name) for pk, name in sessions if pk == int(needle)]
        found = _single_match(needle, by_id)
        if found is not None:
            return found
    folded = needle.casefold()
    exact = [(pk, name) for pk, name in sessions if name.casefold() == folded]
    found = _single_match(needle, exact)
    if found is None:
        partial = [(pk, name) for pk, name in sessions if folded in name.casefold()]
        found = _single_match(needle, partial)
    if found is None:
        raise NotFoundError(f"no chat matches {needle!r}")
    return found


def _transcript_row(row: tuple[Any, ...], chat: ChatRef) -> TranscriptRow:
    pk, date, from_me, text = row
    sender = SENDER_ME if from_me == 1 else (chat.name or SENDER_THEM)
    return TranscriptRow(
        message_id=int(pk),
        ts=utc_iso(date),
        sender=sender,
        text=str(text or ""),
    )


def load_messages(
    conn: sqlite3.Connection,
    chat: ChatRef,
    window: TimeWindow,
    limit: int,
    *,
    newest: bool = False,
) -> tuple[list[TranscriptRow], bool]:
    """Messages of ``chat`` inside ``window``, ascending by date, plus a truncated flag.

    Fetches ``limit + 1`` rows to detect truncation; ``newest`` keeps the newest
    ``limit`` rows instead of the oldest. Media-only rows (``ZTEXT`` NULL) are skipped.
    """
    if limit < 1:
        raise UsageError("limit must be >= 1")
    conds, params = window.sql_conditions("m.ZMESSAGEDATE")
    where = " AND ".join(["m.ZCHATSESSION = ?", "m.ZTEXT IS NOT NULL", *conds])
    direction = "DESC" if newest else "ASC"
    # Safe: where/direction are built from constants and ? placeholders only
    sql = (
        "SELECT m.Z_PK, m.ZMESSAGEDATE, m.ZISFROMME, m.ZTEXT FROM ZWAMESSAGE m "  # nosec B608
        f"WHERE {where} ORDER BY m.ZMESSAGEDATE {direction}, m.Z_PK {direction} LIMIT ?"
    )
    fetched = conn.execute(sql, [chat.chat_id, *params, int(limit) + 1]).fetchall()
    truncated = len(fetched) > limit
    kept = fetched[:limit]
    if newest:
        kept.reverse()
    return [_transcript_row(row, chat) for row in kept], truncated
