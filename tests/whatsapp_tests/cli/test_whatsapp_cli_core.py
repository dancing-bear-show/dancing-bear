"""CLI parser registration, window parsing, pipeline pairs and read-only guard tests."""

from __future__ import annotations

import json
import os
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli_errors import ExitCode
from core.fileutil import file_sha256
from tests.fixtures import capture_stderr, capture_stdout
from tests.whatsapp_tests.cli.shared_fixtures import OLLAMA_PATH, CliCase
from tests.whatsapp_tests.fixtures import (
    SAMPLE_ALICE_ID,
    SAMPLE_QUIET_NAME,
    apple_ts,
    build_sample_db,
    insert_message,
    make_cli_args,
)
from tests.worker_tests.helpers import QueueRootIsolationMixin
from whatsapp.attachments import AttachmentsRequest
from whatsapp.cli.main import _window_from_args, app
from whatsapp.export import ExportRequest
from whatsapp.pipeline import (
    ExportChatProcessor,
    ExportChatProducer,
    ListAttachmentsProcessor,
    ListAttachmentsProducer,
    ListAttachmentsRequest,
    ListThreadsProcessor,
    ListThreadsProducer,
    ListThreadsRequest,
    SummarizeChatProcessor,
    SummarizeChatProducer,
    SummarizeChatRequest,
)
from whatsapp.summarize import SummarizeRequest
from whatsapp.timewindow import TimeWindow, parse_time_window


class TestParserRegistration(unittest.TestCase):
    def parse(self, *argv: str):
        return app.build_parser().parse_args(list(argv))

    def test_threads_flags_and_defaults(self):
        args = self.parse("threads", "--db", "x.sqlite", "--limit", "3", "--format", "csv")
        self.assertEqual((args.db, args.limit, args.format), ("x.sqlite", 3, "csv"))
        defaults = self.parse("threads")
        self.assertEqual((defaults.limit, defaults.format), (50, "json"))

    def test_export_flags_and_defaults(self):
        args = self.parse(
            "export", "--chat", "a", "--since", "2024-01-01", "--until", "2024-02-01",
            "--format", "csv", "--out-dir", "o", "--limit", "9", "--overwrite", "--dry-run",
        )  # fmt: skip
        self.assertEqual(
            (args.chat, args.since, args.until, args.format, args.out_dir, args.limit),
            ("a", "2024-01-01", "2024-02-01", "csv", "o", 9),
        )
        self.assertTrue(args.overwrite and args.dry_run)
        defaults = self.parse("export", "--chat", "a")
        self.assertEqual((defaults.format, defaults.limit), ("md", 100000))
        self.assertFalse(defaults.overwrite or defaults.dry_run)

    def test_attachments_flags_and_defaults(self):
        args = self.parse(
            "attachments", "--chat", "a", "--since", "7d", "--media-root", "m",
            "--extract-to", "d", "--apply", "--limit", "4", "--format", "table",
        )  # fmt: skip
        self.assertEqual(
            (args.media_root, args.extract_to, args.limit, args.format), ("m", "d", 4, "table")
        )
        self.assertTrue(args.apply)
        defaults = self.parse("attachments", "--chat", "a", "--since", "7d")
        self.assertEqual((defaults.limit, defaults.format, defaults.apply), (500, "json", False))

    def test_summarize_flags_and_defaults(self):
        args = self.parse(
            "summarize", "--chat", "a", "--since", "7d", "--model", "m:1", "--no-llm",
            "--dry-run", "--max-messages", "5", "--format", "yaml",
        )  # fmt: skip
        self.assertEqual((args.model, args.max_messages, args.format), ("m:1", 5, "yaml"))
        self.assertTrue(args.no_llm and args.dry_run)
        defaults = self.parse("summarize", "--chat", "a", "--since", "7d")
        self.assertEqual((defaults.max_messages, defaults.format), (2000, "json"))

    def test_since_is_required_for_attachments_and_summarize(self):
        """Fails if --since is optional in the parser: --agentic would advertise it as optional."""
        for command in ("attachments", "summarize"):
            with self.subTest(command=command):
                with capture_stderr(), self.assertRaises(SystemExit) as ctx:
                    self.parse(command, "--chat", "a")
                self.assertEqual(ctx.exception.code, 2)

    def test_chat_is_required_for_chat_commands(self):
        for command in ("export", "attachments", "summarize"):
            with self.subTest(command=command):
                with capture_stderr(), self.assertRaises(SystemExit) as ctx:
                    self.parse(command)
                self.assertEqual(ctx.exception.code, 2)

    def test_unknown_format_rejected(self):
        with capture_stderr(), self.assertRaises(SystemExit):
            self.parse("export", "--chat", "a", "--format", "pdf")
        with capture_stderr(), self.assertRaises(SystemExit):
            self.parse("summarize", "--chat", "a", "--format", "csv")

    def test_search_parser_unchanged(self):
        args = self.parse("search", "--contains", "x", "--from-me", "--since-days", "3", "--json")
        self.assertEqual(args.contains, ["x"])
        self.assertTrue(args.from_me and args.json)
        self.assertEqual((args.since_days, args.limit), (3, 50))
        # the new window flags are not leaked onto search
        self.assertFalse(hasattr(args, "since"))


class TestWindowFromArgs(unittest.TestCase):
    def test_returns_window_and_echoes_resolved_bounds(self):
        args = make_cli_args(since="2024-01-01", until="2024-01-31")
        with capture_stderr() as err:
            window = _window_from_args(args, require_since=False)
        self.assertIsInstance(window, TimeWindow)
        self.assertEqual(window.start, apple_ts(2024, 1, 1))
        self.assertEqual(window.end, apple_ts(2024, 2, 1))
        self.assertIn("window:", err.getvalue())
        self.assertIn("2024-01-01T00:00:00", err.getvalue())

    def test_open_window_allowed_when_since_not_required(self):
        with capture_stderr():
            window = _window_from_args(make_cli_args(), require_since=False)
        self.assertEqual((window.start, window.end), (None, None))

    def test_require_since_missing_raises_usage_error(self):
        from core.cli_errors import UsageError

        with capture_stderr(), self.assertRaises(UsageError):
            _window_from_args(make_cli_args(), require_since=True)

    def test_matches_direct_parse(self):
        with capture_stderr():
            via_cli = _window_from_args(make_cli_args(since="2024-01-05"), require_since=True)
        self.assertEqual(via_cli, parse_time_window("2024-01-05", None))


class TestPipelinePairsDirectly(CliCase):
    """Processor/Producer pairs: errors carry their exit code, success reaches stdout."""

    def test_threads_pair_success(self):
        envelope = ListThreadsProcessor().process(ListThreadsRequest(db_path=self.db, limit=10))
        self.assertTrue(envelope.ok())
        with capture_stdout() as out:
            ListThreadsProducer().produce(envelope)
        self.assertEqual(len(json.loads(out.getvalue())), 3)

    def test_threads_pair_failure_has_not_found_code(self):
        envelope = ListThreadsProcessor().process(
            ListThreadsRequest(db_path=os.path.join(self.tmpdir, "absent.sqlite"))
        )
        self.assertFalse(envelope.ok())
        self.assertEqual(envelope.diagnostics["code"], int(ExitCode.NOT_FOUND))

    def test_export_pair_success_and_usage_failure(self):
        window = parse_time_window(None, None)
        request = ExportRequest(
            chat="alice", window=window, fmt="json", db_path=self.db, out_dir=self.out
        )
        first = ExportChatProcessor().process(request)
        self.assertTrue(first.ok())
        with capture_stdout() as out:
            ExportChatProducer().produce(first)
        self.assertEqual(json.loads(out.getvalue())["messages"], 3)
        second = ExportChatProcessor().process(request)
        self.assertFalse(second.ok())
        self.assertEqual(second.diagnostics["code"], int(ExitCode.USAGE))

    def test_attachments_pair_failure_for_missing_schema(self):
        plain = os.path.join(self.tmpdir, "plain.sqlite")
        build_sample_db(plain)
        request = AttachmentsRequest(
            chat="alice", window=parse_time_window("2024-01-01", None), db_path=plain
        )
        envelope = ListAttachmentsProcessor().process(ListAttachmentsRequest(request))
        self.assertFalse(envelope.ok())
        self.assertEqual(envelope.diagnostics["code"], int(ExitCode.USAGE))
        with capture_stdout() as out, capture_stderr() as err:
            ListAttachmentsProducer().produce(envelope)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("ZWAMEDIAITEM", err.getvalue())

    def test_summarize_pair_success(self):
        request = SummarizeRequest(
            chat="alice", window=parse_time_window("2024-01-01", None), db_path=self.db, no_llm=True
        )
        envelope = SummarizeChatProcessor().process(SummarizeChatRequest(request))
        self.assertTrue(envelope.ok())
        with capture_stdout() as out:
            SummarizeChatProducer().produce(envelope)
        self.assertEqual(json.loads(out.getvalue())["mode"], "stats-only")


class TestReadOnlyGuard(QueueRootIsolationMixin, CliCase):
    """No command may change the source database."""

    def setUp(self) -> None:
        super().setUp()
        self.setup_queue_root()
        self.add_media()

    def assertDbUnchanged(self, *argv: str) -> None:
        before = file_sha256(self.db)
        mtime = os.stat(self.db).st_mtime_ns
        code, _, _ = self.invoke(*argv)
        self.assertEqual(code, 0)
        self.assertEqual(file_sha256(self.db), before)
        self.assertEqual(os.stat(self.db).st_mtime_ns, mtime)

    def test_threads(self):
        self.assertDbUnchanged("threads", "--db", self.db)

    def test_export(self):
        self.assertDbUnchanged("export", "--db", self.db, "--chat", "alice", "--out-dir", self.out)

    def test_attachments(self):
        dest = str(Path(self.tmpdir) / "extracted")
        self.assertDbUnchanged(
            "attachments", "--db", self.db, "--chat", "alice", "--since", "2024-01-01",
            "--extract-to", dest, "--apply",
        )  # fmt: skip

    def test_summarize(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=True):
            self.assertDbUnchanged(
                "summarize", "--db", self.db, "--chat", "alice", "--since", "2024-01-01"
            )

    def test_quiet_chat_summarize_no_llm(self):
        before = file_sha256(self.db)
        code, out, _ = self.invoke(
            "summarize",
            "--db",
            self.db,
            "--chat",
            SAMPLE_QUIET_NAME,
            "--since",
            "2024-01-01",
            "--no-llm",
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["stats"]["messages"], 0)
        self.assertEqual(file_sha256(self.db), before)


class TestSearchUnaffected(CliCase):
    def test_search_still_reads_the_same_database(self):
        conn = sqlite3.connect(self.db)
        try:
            insert_message(
                conn, 900, SAMPLE_ALICE_ID, "needle in haystack", 0, apple_ts(2024, 1, 5)
            )
            conn.commit()
        finally:
            conn.close()
        code, out, _ = self.invoke("search", "--db", self.db, "--contains", "needle", "--json")
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual([r["text"] for r in rows], ["needle in haystack"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
