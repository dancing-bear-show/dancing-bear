"""WhatsApp domain test fixtures and factories.

Domain-specific helpers for whatsapp tests.  Import from here rather than
constructing MagicMock args or ad-hoc sqlite schemas inline — keeps all
default values in one place so that a field rename only needs one fix.

All data is synthetic: invented chat and participant names only.

The media table built by ``create_chat_db(with_media=True)`` follows the
ASSUMED ZWAMEDIAITEM schema from the attachments design; it was not checked
against a real WhatsApp database.
"""

from __future__ import annotations

import argparse
import calendar
import sqlite3
from unittest.mock import MagicMock

# Seconds between the Unix epoch and the Apple epoch (2001-01-01). A literal on
# purpose: the fixtures must not depend on the code under test.
_APPLE_EPOCH_OFFSET = 978307200


def make_mock_search_args(**overrides) -> MagicMock:
    """Return a MagicMock pre-configured to look like parsed search args.

    All fields mirror the argparse namespace produced by cmd_search:
      from_me, from_them, db, contains, match_all, match_any,
      contact, since_days, limit, json.

    Pass keyword arguments to override any default:

        args = make_mock_search_args(from_me=True, contains=["hello"])
    """
    args = MagicMock()
    args.from_me = overrides.get("from_me", False)
    args.from_them = overrides.get("from_them", False)
    args.db = overrides.get("db", None)
    args.contains = overrides.get("contains", [])
    args.match_all = overrides.get("match_all", False)
    args.match_any = overrides.get("match_any", False)
    args.contact = overrides.get("contact", None)
    args.since_days = overrides.get("since_days", None)
    args.limit = overrides.get("limit", 50)
    args.json = overrides.get("json", False)
    return args


def make_cli_args(**overrides: object) -> argparse.Namespace:
    """Return a real argparse.Namespace for the new command handlers.

    A Namespace, not a MagicMock: handlers read options with ``getattr(args,
    name, default)``, and ``getattr`` on a MagicMock returns a truthy Mock for
    every unset name instead of the default.  Only ``db`` is pre-set; pass the
    options the command under test needs.
    """
    values: dict[str, object] = {"db": None}
    values.update(overrides)
    return argparse.Namespace(**values)


def apple_ts(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> float:
    """Apple-epoch seconds for a UTC wall-clock time."""
    unix = calendar.timegm((year, month, day, hour, minute, 0, 0, 0, 0))
    return float(unix - _APPLE_EPOCH_OFFSET)


def create_chat_db(path: str, *, with_media: bool = False) -> None:
    """Create a minimal ZWACHATSESSION/ZWAMESSAGE database at ``path``.

    ``with_media=True`` also creates the ASSUMED ZWAMEDIAITEM table; without it
    the table is absent so tests can prove the usage-level error.
    """
    conn = sqlite3.connect(path)
    try:
        conn.executescript("""
            CREATE TABLE ZWACHATSESSION (
                Z_PK INTEGER PRIMARY KEY,
                ZPARTNERNAME TEXT
            );
            CREATE TABLE ZWAMESSAGE (
                Z_PK INTEGER PRIMARY KEY,
                ZCHATSESSION INTEGER,
                ZTEXT TEXT,
                ZISFROMME INTEGER,
                ZMESSAGEDATE REAL
            );
        """)
        if with_media:
            conn.executescript("""
                CREATE TABLE ZWAMEDIAITEM (
                    Z_PK INTEGER PRIMARY KEY,
                    ZMESSAGE INTEGER,
                    ZMEDIALOCALPATH TEXT,
                    ZFILESIZE INTEGER
                );
            """)
        conn.commit()
    finally:
        conn.close()


def create_chat_db_without_media_size(path: str) -> None:
    """Like ``create_chat_db(with_media=True)`` but ZWAMEDIAITEM has no ZFILESIZE."""
    create_chat_db(path)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, "
            "ZMEDIALOCALPATH TEXT)"
        )
        conn.commit()
    finally:
        conn.close()


def create_chat_db_with_media_missing_path_column(path: str) -> None:
    """ZWAMEDIAITEM exists but lacks the required ZMEDIALOCALPATH column."""
    create_chat_db(path)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER)")
        conn.commit()
    finally:
        conn.close()


def _row_exists(conn: sqlite3.Connection, table: str, pk: int) -> bool:
    # table is only ever a literal from this module, never user input
    return conn.execute(f"SELECT 1 FROM {table} WHERE Z_PK = ?", (pk,)).fetchone() is not None  # nosec B608


def insert_session(conn: sqlite3.Connection, pk: int, name: str | None) -> None:
    conn.execute("INSERT INTO ZWACHATSESSION (Z_PK, ZPARTNERNAME) VALUES (?, ?)", (pk, name))


def insert_message(
    conn: sqlite3.Connection,
    pk: int,
    session_pk: int,
    text: str | None,
    from_me: int | None,
    date: float,
) -> None:
    """Insert a message; raise ValueError if ``session_pk`` was never inserted."""
    if not _row_exists(conn, "ZWACHATSESSION", session_pk):
        raise ValueError(f"insert_message: unknown chat session {session_pk}")
    conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZTEXT, ZISFROMME, ZMESSAGEDATE) VALUES (?,?,?,?,?)",
        (pk, session_pk, text, from_me, date),
    )


def insert_media(
    conn: sqlite3.Connection,
    pk: int,
    message_pk: int,
    local_path: str | None,
    size: int | None = None,
) -> None:
    """Insert a media row (ASSUMED schema); raise ValueError for an unknown message id.

    A table without ZFILESIZE (``create_chat_db_without_media_size``) gets the
    row without a size.
    """
    if not _row_exists(conn, "ZWAMESSAGE", message_pk):
        raise ValueError(f"insert_media: unknown message {message_pk}")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ZWAMEDIAITEM)")}
    if "ZFILESIZE" in columns:
        conn.execute(
            "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMESSAGE, ZMEDIALOCALPATH, ZFILESIZE) VALUES (?,?,?,?)",
            (pk, message_pk, local_path, size),
        )
    else:
        conn.execute(
            "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMESSAGE, ZMEDIALOCALPATH) VALUES (?,?,?)",
            (pk, message_pk, local_path),
        )


# Ids and names of the shared synthetic database built by ``build_sample_db``.
SAMPLE_ALICE_ID = 1
SAMPLE_ALICE_NAME = "Alice Example"
SAMPLE_QUIET_ID = 2
SAMPLE_QUIET_NAME = "Quiet Chat"
SAMPLE_NON_LATIN_ID = 3
SAMPLE_NON_LATIN_NAME = "日本語"
# (message pk, text, from_me, Apple-epoch date) for the Alice chat, oldest first.
SAMPLE_ALICE_MESSAGES = (
    (101, "hello from alice", 0, apple_ts(2024, 1, 1, 10)),
    (102, "reply from me", 1, apple_ts(2024, 1, 2, 10)),
    (103, "see you, bye", 0, apple_ts(2024, 1, 3, 10)),
)


def build_sample_db(path: str, *, with_media: bool = False) -> None:
    """Create a small shared database: a 3-message chat, an empty chat, a non-Latin chat."""
    create_chat_db(path, with_media=with_media)
    conn = sqlite3.connect(path)
    try:
        insert_session(conn, SAMPLE_ALICE_ID, SAMPLE_ALICE_NAME)
        insert_session(conn, SAMPLE_QUIET_ID, SAMPLE_QUIET_NAME)
        insert_session(conn, SAMPLE_NON_LATIN_ID, SAMPLE_NON_LATIN_NAME)
        for pk, text, from_me, date in SAMPLE_ALICE_MESSAGES:
            insert_message(conn, pk, SAMPLE_ALICE_ID, text, from_me, date)
        insert_message(conn, 301, SAMPLE_NON_LATIN_ID, "konnichiwa", 0, apple_ts(2024, 1, 4, 10))
        conn.commit()
    finally:
        conn.close()
