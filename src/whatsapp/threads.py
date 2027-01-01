"""WhatsApp chat listing, chat resolution and bounded transcript loading.

Read-only. Shared by export and summarize. All timestamps are UTC
(``YYYY-MM-DDTHH:MM:SSZ``), unlike ``search`` which prints local time.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from core.cli_errors import NotFoundError, UsageError
from whatsapp.common import SENDER_ME, SENDER_THEM, utc_iso
from whatsapp.search import open_readonly, resolve_db_path
from whatsapp.timewindow import TimeWindow

THREAD_HEADERS: list[str] = ["chat_id", "name", "messages", "last_activity"]

_MAX_CANDIDATES = 10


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
    if needle.isascii() and needle.isdigit():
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


def message_where(chat: ChatRef, window: TimeWindow) -> tuple[str, list[Any]]:
    """WHERE clause (alias ``m``) and params selecting a chat's text messages in ``window``.

    Shared by the transcript loader and the stats query so both describe the same rows.
    Media-only rows (``ZTEXT`` NULL) are excluded. The clause is built from constants
    and ``?`` placeholders only.
    """
    conds, params = window.sql_conditions("m.ZMESSAGEDATE")
    where = " AND ".join(["m.ZCHATSESSION = ?", "m.ZTEXT IS NOT NULL", *conds])
    return where, [chat.chat_id, *params]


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
    where, params = message_where(chat, window)
    direction = "DESC" if newest else "ASC"
    # Safe: where/direction are built from constants and ? placeholders only
    sql = (
        "SELECT m.Z_PK, m.ZMESSAGEDATE, m.ZISFROMME, m.ZTEXT FROM ZWAMESSAGE m "  # nosec B608
        f"WHERE {where} ORDER BY m.ZMESSAGEDATE {direction}, m.Z_PK {direction} LIMIT ?"
    )
    fetched = conn.execute(sql, [*params, int(limit) + 1]).fetchall()
    truncated = len(fetched) > limit
    kept = fetched[:limit]
    if newest:
        kept.reverse()
    return [_transcript_row(row, chat) for row in kept], truncated
