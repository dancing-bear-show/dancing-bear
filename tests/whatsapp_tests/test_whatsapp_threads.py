"""Tests for whatsapp.threads: chat listing, chat resolution and transcript loading.

Synthetic database only; chat and participant names are invented.
"""

from __future__ import annotations

import inspect
import os
import sqlite3
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from core.cli_errors import ExitCode, NotFoundError, UsageError
from tests.fixtures import TempDirMixin
from tests.whatsapp_tests.fixtures import apple_ts, create_chat_db, insert_message, insert_session
from whatsapp import threads
from whatsapp.search import open_readonly
from whatsapp.threads import (
    THREAD_HEADERS,
    ChatRef,
    ThreadRow,
    TranscriptRow,
    list_threads,
    load_messages,
    resolve_chat,
    run_threads,
)
from whatsapp.timewindow import parse_time_window

NOW = datetime(2024, 3, 1, tzinfo=UTC)

ALICE = 1
TEAM = 2
ELODIE = 3
EMPTY = 4
PROJECT = 5
ALICE_TWO = 6
STRASSE = 7
TEAM_EXACT = 8


class ThreadsDbCase(TempDirMixin, unittest.TestCase):
    """Builds a synthetic ChatStorage with several invented chats."""

    def setUp(self) -> None:
        super().setUp()
        self.db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        create_chat_db(self.db)
        conn = sqlite3.connect(self.db)
        try:
            for pk, name in (
                (ALICE, "Alice Example"),
                (TEAM, "Team Sample"),
                (ELODIE, "Élodie Sample"),
                (EMPTY, "Quiet Chat"),
                (PROJECT, "Project_100%"),
                (ALICE_TWO, "Alice Exemplar"),
                (STRASSE, "Straße Gang"),
                (TEAM_EXACT, "Team"),
            ):
                insert_session(conn, pk, name)
            # Alice Example: five text messages on Jan 1..5, 10:00 UTC, alternating sender
            for i in range(5):
                insert_message(
                    conn, 10 + i, ALICE, f"alice msg {i}", i % 2, apple_ts(2024, 1, 1 + i, 10)
                )
            # media-only message (NULL text) is never a transcript row
            insert_message(conn, 20, ALICE, None, 0, apple_ts(2024, 1, 6, 10))
            insert_message(conn, 30, TEAM, "team hello", 0, apple_ts(2024, 2, 20, 8, 15))
            insert_message(conn, 31, TEAM, "team reply", 1, apple_ts(2024, 2, 21, 9, 45))
            insert_message(conn, 40, ELODIE, "bonjour", 0, apple_ts(2024, 1, 2, 12))
            insert_message(conn, 50, PROJECT, "percent chat", 0, apple_ts(2024, 1, 3, 12))
            insert_message(conn, 60, STRASSE, "hallo", 0, apple_ts(2024, 1, 4, 12))
            conn.commit()
        finally:
            conn.close()

    def open(self):
        return open_readonly(self.db)


class TestListThreads(ThreadsDbCase):
    def _by_id(self, **kwargs) -> dict[int, ThreadRow]:
        return {row.chat_id: row for row in list_threads(self.db, **kwargs)}

    def test_headers_match_row_fields(self):
        self.assertEqual(THREAD_HEADERS, ["chat_id", "name", "messages", "last_activity"])
        self.assertEqual(list(ThreadRow.__dataclass_fields__), THREAD_HEADERS)

    def test_counts_and_names(self):
        rows = self._by_id()
        self.assertEqual(rows[ALICE].name, "Alice Example")
        self.assertEqual(rows[ALICE].messages, 5)
        self.assertEqual(rows[TEAM].messages, 2)

    def test_last_activity_is_utc_iso(self):
        rows = self._by_id()
        self.assertEqual(rows[TEAM].last_activity, "2024-02-21T09:45:00Z")
        self.assertEqual(rows[ALICE].last_activity, "2024-01-05T10:00:00Z")

    def test_empty_chat_has_zero_messages_and_blank_activity(self):
        row = self._by_id()[EMPTY]
        self.assertEqual(row.messages, 0)
        self.assertEqual(row.last_activity, "")

    def test_every_chat_listed(self):
        self.assertEqual(
            set(self._by_id()),
            {ALICE, TEAM, ELODIE, EMPTY, PROJECT, ALICE_TWO, STRASSE, TEAM_EXACT},
        )

    def test_limit_bounds_result(self):
        self.assertEqual(len(list_threads(self.db, limit=3)), 3)
        self.assertEqual(len(list_threads(self.db, limit=1)), 1)

    def test_limit_larger_than_chats_returns_all(self):
        self.assertEqual(len(list_threads(self.db, limit=500)), 8)

    def test_missing_db_raises_not_found(self):
        with self.assertRaises(NotFoundError):
            list_threads(os.path.join(self.tmpdir, "absent.sqlite"))

    def test_database_file_not_modified(self):
        before = os.stat(self.db).st_mtime_ns
        list_threads(self.db)
        self.assertEqual(os.stat(self.db).st_mtime_ns, before)


class TestRunThreads(ThreadsDbCase):
    def test_returns_thread_rows(self):
        rows = run_threads(self.db, limit=2)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(isinstance(row, ThreadRow) for row in rows))

    def test_delegates_to_list_threads(self):
        real_signature = inspect.signature(list_threads)
        sentinel = [ThreadRow(chat_id=9, name="Fake", messages=1, last_activity="")]
        with patch.object(threads, "list_threads", autospec=True, return_value=sentinel) as mocked:
            result = run_threads(self.db, limit=7)
        self.assertEqual(mocked.call_count, 1)
        bound = real_signature.bind(*mocked.call_args.args, **mocked.call_args.kwargs)
        self.assertEqual(bound.arguments["db_path"], self.db)
        self.assertEqual(bound.arguments["limit"], 7)
        self.assertEqual(result, sentinel)

    def test_missing_db_propagates(self):
        with self.assertRaises(NotFoundError):
            run_threads(os.path.join(self.tmpdir, "absent.sqlite"))


class TestResolveChat(ThreadsDbCase):
    def resolve(self, query: str) -> ChatRef:
        with self.open() as conn:
            return resolve_chat(conn, query)

    def test_by_numeric_id(self):
        ref = self.resolve(str(TEAM))
        self.assertEqual(ref, ChatRef(chat_id=TEAM, name="Team Sample"))

    def test_numeric_id_missing_is_not_found(self):
        with self.assertRaises(NotFoundError):
            self.resolve("999")

    def test_non_ascii_digits_are_a_name_not_an_id(self):
        """'²'.isdigit() is True but int('²') raises; it must fall through to name lookup."""
        with self.assertRaises(NotFoundError):
            self.resolve("²")

    def test_exact_name_case_insensitive(self):
        self.assertEqual(self.resolve("alice example").chat_id, ALICE)
        self.assertEqual(self.resolve("ALICE EXAMPLE").chat_id, ALICE)

    def test_exact_name_wins_over_substring(self):
        """'team' is a substring of 'Team Sample' but exactly equals 'Team'."""
        self.assertEqual(self.resolve("team").chat_id, TEAM_EXACT)
        self.assertEqual(self.resolve("Team Sample").chat_id, TEAM)

    def test_unique_substring(self):
        self.assertEqual(self.resolve("team s").chat_id, TEAM)

    def test_ambiguous_substring_is_usage_error_listing_candidates(self):
        with self.assertRaises(UsageError) as ctx:
            self.resolve("alice")
        message = str(ctx.exception)
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertIn("Alice Example", message)
        self.assertIn("Alice Exemplar", message)
        self.assertNotIn("Team Sample", message)

    def test_missing_name_is_not_found(self):
        with self.assertRaises(NotFoundError) as ctx:
            self.resolve("nobody here")
        self.assertEqual(ctx.exception.code, ExitCode.NOT_FOUND)

    def test_blank_query_is_usage_error(self):
        for blank in ("", "   "):
            with self.subTest(blank=blank):
                with self.assertRaises(UsageError):
                    self.resolve(blank)

    def test_percent_is_literal_not_wildcard(self):
        """A LIKE-based match would find every chat for '%' and be ambiguous."""
        self.assertEqual(self.resolve("%").chat_id, PROJECT)
        self.assertEqual(self.resolve("100%").chat_id, PROJECT)

    def test_underscore_is_literal_not_wildcard(self):
        self.assertEqual(self.resolve("project_").chat_id, PROJECT)
        with self.assertRaises(NotFoundError):
            self.resolve("Pro_ect")  # LIKE would match 'Project_100%'

    def test_non_ascii_name_matches_by_casefold(self):
        self.assertEqual(self.resolve("élodie").chat_id, ELODIE)
        self.assertEqual(self.resolve("ÉLODIE").chat_id, ELODIE)

    def test_casefold_beyond_ascii(self):
        """str.lower() would leave 'ß' alone; casefold maps 'STRASSE' to 'strasse'."""
        self.assertEqual(self.resolve("Straße").chat_id, STRASSE)
        self.assertEqual(self.resolve("STRASSE").chat_id, STRASSE)

    def test_non_ascii_non_match(self):
        with self.assertRaises(NotFoundError):
            self.resolve("zoë")


class TestLoadMessages(ThreadsDbCase):
    ALICE_REF = ChatRef(chat_id=ALICE, name="Alice Example")

    def load(self, window=None, limit: int = 100, **kwargs):
        window = window or parse_time_window(None, None, now=NOW)
        with self.open() as conn:
            return load_messages(conn, self.ALICE_REF, window, limit, **kwargs)

    def test_returns_transcript_rows_ascending(self):
        rows, truncated = self.load()
        self.assertFalse(truncated)
        self.assertTrue(all(isinstance(r, TranscriptRow) for r in rows))
        self.assertEqual([r.text for r in rows], [f"alice msg {i}" for i in range(5)])
        self.assertEqual([r.message_id for r in rows], [10, 11, 12, 13, 14])

    def test_ts_is_utc_iso(self):
        rows, _ = self.load()
        self.assertEqual(rows[0].ts, "2024-01-01T10:00:00Z")
        self.assertEqual(rows[4].ts, "2024-01-05T10:00:00Z")

    def test_sender_me_and_partner(self):
        rows, _ = self.load()
        self.assertEqual(rows[0].sender, "Alice Example")
        self.assertEqual(rows[1].sender, "me")

    def test_null_text_excluded(self):
        rows, _ = self.load()
        self.assertNotIn(20, [r.message_id for r in rows])

    def test_truncated_flag_set_when_over_limit(self):
        rows, truncated = self.load(limit=3)
        self.assertTrue(truncated)
        self.assertEqual(len(rows), 3)
        # default keeps the oldest rows
        self.assertEqual([r.message_id for r in rows], [10, 11, 12])

    def test_not_truncated_when_exactly_limit(self):
        rows, truncated = self.load(limit=5)
        self.assertFalse(truncated)
        self.assertEqual(len(rows), 5)

    def test_newest_keeps_newest_rows_in_ascending_order(self):
        rows, truncated = self.load(limit=2, newest=True)
        self.assertTrue(truncated)
        self.assertEqual([r.message_id for r in rows], [13, 14])

    def test_window_start_inclusive(self):
        window = parse_time_window("2024-01-03T10:00:00Z", None, now=NOW)
        rows, _ = self.load(window)
        self.assertEqual([r.message_id for r in rows], [12, 13, 14])

    def test_window_just_after_start_excludes_boundary_row(self):
        window = parse_time_window("2024-01-03T10:00:01Z", None, now=NOW)
        rows, _ = self.load(window)
        self.assertEqual([r.message_id for r in rows], [13, 14])

    def test_window_end_exclusive(self):
        window = parse_time_window(None, "2024-01-03T10:00:00Z", now=NOW)
        rows, _ = self.load(window)
        self.assertEqual([r.message_id for r in rows], [10, 11])

    def test_window_both_bounds(self):
        window = parse_time_window("2024-01-02", "2024-01-03", now=NOW)
        rows, _ = self.load(window)
        self.assertEqual([r.message_id for r in rows], [11, 12])

    def test_window_with_no_matches_is_empty_not_truncated(self):
        window = parse_time_window("2025-01-01", None, now=NOW)
        rows, truncated = self.load(window)
        self.assertEqual(rows, [])
        self.assertFalse(truncated)

    def test_other_chats_messages_not_included(self):
        rows, _ = self.load()
        self.assertNotIn("team hello", [r.text for r in rows])

    def test_partner_name_blank_falls_back_to_them(self):
        conn = sqlite3.connect(self.db)
        try:
            insert_session(conn, 80, "")
            insert_message(conn, 81, 80, "nameless", 0, apple_ts(2024, 1, 1))
            conn.commit()
        finally:
            conn.close()
        with self.open() as conn:
            rows, _ = load_messages(
                conn, ChatRef(80, ""), parse_time_window(None, None, now=NOW), 10
            )
        self.assertEqual(rows[0].sender, "them")


if __name__ == "__main__":
    unittest.main(verbosity=2)
