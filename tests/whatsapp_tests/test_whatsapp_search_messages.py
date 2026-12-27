"""Tests for whatsapp.search.search_messages, open_readonly and resolve_db_path.

Covers:
- db path expansion via os.path.expanduser
- NotFoundError when ChatStorage db does not exist
- SQL execution returning correct MessageRow values
- None-coalescing for ts, partner, from_me, text columns
- open_readonly: read-only URI mode and connection closed after the block
"""

from __future__ import annotations

import os
import sqlite3
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

from core.cli_errors import NotFoundError
from tests.fixtures import TempDirMixin
from tests.whatsapp_tests.fixtures import create_chat_db, insert_message, insert_session
from whatsapp import search
from whatsapp.search import MessageQuery, MessageRow, search_messages


class TestSearchMessagesNotFound(unittest.TestCase):
    """search_messages raises NotFoundError when the db path does not exist."""

    def test_raises_not_found_for_missing_path(self):
        with self.assertRaises(NotFoundError):
            search_messages(db_path="/nonexistent/path/ChatStorage.sqlite")

    def test_raises_not_found_with_default_path_absent(self):
        """NotFoundError when the default path is absent.

        default_db_path is patched to a guaranteed-missing path rather than
        skipping when a real WhatsApp database exists: a self-skipping test
        silently contributes nothing on any machine that has WhatsApp installed.
        """
        missing = "/nonexistent-whatsapp-default/ChatStorage.sqlite"
        with patch.object(search, "default_db_path", return_value=missing):
            with self.assertRaises(NotFoundError) as ctx:
                search_messages()
        self.assertIn(missing, str(ctx.exception))

    def test_tilde_path_expanded_before_checking(self):
        """A ~/... path is expanded before the existence check."""
        with self.assertRaises(NotFoundError) as ctx:
            search_messages(db_path="~/nonexistent-whatsapp-test/ChatStorage.sqlite")
        # Asserting only NotFoundError would pass even if expansion never
        # happened, since the literal "~/..." path is equally nonexistent.
        # The message carries the resolved path, so check the tilde is gone.
        message = str(ctx.exception)
        self.assertNotIn("~", message)
        self.assertIn(os.path.expanduser("~"), message)


class TestResolveDbPath(TempDirMixin, unittest.TestCase):
    """resolve_db_path: expanduser + exists, shared by search and the new commands."""

    def test_existing_path_returned(self):
        db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        create_chat_db(db)
        self.assertEqual(search.resolve_db_path(db), db)

    def test_missing_path_message_unchanged(self):
        missing = os.path.join(self.tmpdir, "absent.sqlite")
        with self.assertRaises(NotFoundError) as ctx:
            search.resolve_db_path(missing)
        self.assertIn(f"WhatsApp ChatStorage not found: {missing}", str(ctx.exception))

    def test_none_uses_default_db_path(self):
        db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        create_chat_db(db)
        with patch.object(search, "default_db_path", return_value=db) as default:
            self.assertEqual(search.resolve_db_path(None), db)
        self.assertEqual(default.call_count, 1)

    def test_tilde_expanded(self):
        with self.assertRaises(NotFoundError) as ctx:
            search.resolve_db_path("~/nonexistent-whatsapp-test/ChatStorage.sqlite")
        self.assertNotIn("~", str(ctx.exception))


class TestOpenReadonly(TempDirMixin, unittest.TestCase):
    """open_readonly yields a read-only connection and always closes it."""

    def _db(self) -> str:
        db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        create_chat_db(db)
        return db

    def test_reads_work(self):
        db = self._db()
        with search.open_readonly(db) as conn:
            count = conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0]
        self.assertEqual(count, 0)

    def test_write_is_rejected(self):
        """Fails if the mode=ro URI is dropped from the opener."""
        db = self._db()
        with search.open_readonly(db) as conn:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO ZWACHATSESSION (Z_PK, ZPARTNERNAME) VALUES (1, 'x')")
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE extra (a INTEGER)")

    def test_connection_closed_after_block(self):
        db = self._db()
        with search.open_readonly(db) as conn:
            conn.execute("SELECT 1")
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_connection_closed_when_block_raises(self):
        db = self._db()
        holder: list[sqlite3.Connection] = []

        def use_then_fail() -> None:
            with search.open_readonly(db) as conn:
                holder.append(conn)
                raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            use_then_fail()
        with self.assertRaises(sqlite3.ProgrammingError):
            holder[0].execute("SELECT 1")

    def test_uri_special_characters_in_path_open_the_named_file(self):
        """'#', '?' and '%' in a directory name are path characters, not URI syntax."""
        for dirname in ("a#b", "a?b", "a%41b", "a b"):
            with self.subTest(dirname=dirname):
                folder = os.path.join(self.tmpdir, dirname)
                os.mkdir(folder)
                db = os.path.join(folder, "ChatStorage.sqlite")
                create_chat_db(db)
                with search.open_readonly(db) as conn:
                    count = conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0]
                self.assertEqual(count, 0)

    def test_missing_file_raises_operational_error(self):
        missing = os.path.join(self.tmpdir, "absent.sqlite")
        with self.assertRaises(sqlite3.OperationalError):
            with search.open_readonly(missing):
                self.fail("opened a missing database")
        self.assertFalse(os.path.exists(missing))

    def test_search_messages_closes_its_connection(self):
        db = self._db()
        closed: list[sqlite3.Connection] = []
        real_open = search.open_readonly

        @contextmanager
        def spy_open(path: str) -> Iterator[sqlite3.Connection]:
            with real_open(path) as conn:
                closed.append(conn)
                yield conn

        with patch.object(search, "open_readonly", side_effect=spy_open) as opener:
            search_messages(db_path=db, query=MessageQuery(limit=1))
        self.assertEqual(opener.call_count, 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            closed[0].execute("SELECT 1")


class TestSearchMessagesReturnsRows(TempDirMixin, unittest.TestCase):
    """search_messages executes SQL and returns correctly typed MessageRow objects."""

    def _db_path(self, name: str = "ChatStorage.sqlite") -> str:
        return os.path.join(self.tmpdir, name)

    def test_happy_path_returns_message_rows(self):
        """A single row in the db is returned as a MessageRow."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Alice")
        insert_message(conn, 1, 1, "Hello there", 1, 1000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(limit=10))

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertIsInstance(row, MessageRow)
        self.assertEqual(row.partner, "Alice")
        self.assertEqual(row.from_me, 1)
        self.assertEqual(row.text, "Hello there")
        self.assertIsInstance(row.ts, str)

    def test_returns_empty_list_when_no_messages(self):
        """Empty db yields empty list."""
        db = self._db_path()
        create_chat_db(db)

        rows = search_messages(db_path=db, query=MessageQuery(limit=10))

        self.assertEqual(rows, [])

    def test_none_coalescing_for_partner(self):
        """None ZPARTNERNAME is coalesced to empty string."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, None)
        insert_message(conn, 1, 1, "text", 0, 1000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(limit=10))

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].partner, "")

    def test_none_coalescing_for_text_is_excluded_by_where(self):
        """None ZTEXT rows are excluded by WHERE ZTEXT IS NOT NULL."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Bob")
        insert_message(conn, 1, 1, None, 0, 1000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(limit=10))

        self.assertEqual(rows, [])

    def test_none_coalescing_for_from_me(self):
        """None ZISFROMME is coalesced to int 0."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Carol")
        insert_message(conn, 1, 1, "hi", None, 1000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(limit=10))

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].from_me, 0)

    def test_limit_is_respected(self):
        """limit parameter caps the number of rows returned."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Alice")
        for i in range(5):
            insert_message(conn, i + 1, 1, f"msg {i}", 0, float(i + 1))
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(limit=3))

        self.assertEqual(len(rows), 3)

    def test_contains_filter_applied(self):
        """contains filter narrows results to matching messages."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Dave")
        insert_message(conn, 1, 1, "hello world", 0, 1000.0)
        insert_message(conn, 2, 1, "goodbye", 0, 2000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(contains=["hello"], limit=10))

        self.assertEqual(len(rows), 1)
        self.assertIn("hello", rows[0].text)

    def test_from_me_filter_true(self):
        """from_me=True returns only outgoing messages."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Eve")
        insert_message(conn, 1, 1, "outgoing", 1, 1000.0)
        insert_message(conn, 2, 1, "incoming", 0, 2000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(from_me=True, limit=10))

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].from_me, 1)
        self.assertEqual(rows[0].text, "outgoing")

    def test_from_me_filter_false(self):
        """from_me=False returns only incoming messages."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Frank")
        insert_message(conn, 1, 1, "outgoing", 1, 1000.0)
        insert_message(conn, 2, 1, "incoming", 0, 2000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(from_me=False, limit=10))

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].from_me, 0)
        self.assertEqual(rows[0].text, "incoming")

    def test_default_query_used_when_none(self):
        """Passing query=None falls back to MessageQuery() defaults."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Alice")
        insert_message(conn, 1, 1, "test msg", 0, 1000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=None)

        self.assertEqual(len(rows), 1)

    def test_multiple_messages_returned_in_order(self):
        """Multiple messages are returned ordered by ZMESSAGEDATE DESC."""
        db = self._db_path()
        create_chat_db(db)
        conn = sqlite3.connect(db)
        insert_session(conn, 1, "Group")
        insert_message(conn, 1, 1, "first", 0, 1000.0)
        insert_message(conn, 2, 1, "second", 0, 2000.0)
        insert_message(conn, 3, 1, "third", 0, 3000.0)
        conn.commit()
        conn.close()

        rows = search_messages(db_path=db, query=MessageQuery(limit=10))

        self.assertEqual(len(rows), 3)
        # DESC order: third, second, first
        self.assertEqual(rows[0].text, "third")
        self.assertEqual(rows[2].text, "first")


class TestFixtureGuards(TempDirMixin, unittest.TestCase):
    """The shared fixtures fail fast on a dangling reference (fake-silent-miss)."""

    def test_insert_message_unknown_session_raises(self):
        db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        create_chat_db(db)
        conn = sqlite3.connect(db)
        try:
            with self.assertRaises(ValueError):
                insert_message(conn, 1, 99, "orphan", 0, 1.0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0], 0)
        finally:
            conn.close()

    def test_insert_message_known_session_inserts(self):
        db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        create_chat_db(db)
        conn = sqlite3.connect(db)
        try:
            insert_session(conn, 1, "Alice Example")
            insert_message(conn, 1, 1, "hi", 0, 1.0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0], 1)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
