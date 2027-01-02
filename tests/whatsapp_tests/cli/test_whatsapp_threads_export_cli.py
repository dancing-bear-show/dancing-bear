"""CLI tests for the threads and export commands."""

from __future__ import annotations

import csv
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli_errors import ExitCode
from core.pipeline import ResultEnvelope
from tests.fixtures import capture_stderr, capture_stdout
from tests.whatsapp_tests.cli.shared_fixtures import CliCase
from tests.whatsapp_tests.fixtures import (
    SAMPLE_ALICE_ID,
    SAMPLE_ALICE_NAME,
    create_chat_db,
    make_cli_args,
)
from whatsapp.cli import main as cli_main
from whatsapp.cli.main import cmd_export, cmd_threads
from whatsapp.pipeline import ExportChatProcessor, ListThreadsProcessor


class TestThreadsCommand(CliCase):
    def test_json_rows(self):
        code, out, _ = self.invoke("threads", "--db", self.db)
        self.assertEqual(code, 0)
        rows = {r["chat_id"]: r for r in json.loads(out)}
        self.assertEqual(rows[SAMPLE_ALICE_ID]["name"], SAMPLE_ALICE_NAME)
        self.assertEqual(rows[SAMPLE_ALICE_ID]["messages"], 3)
        self.assertEqual(rows[SAMPLE_ALICE_ID]["last_activity"], "2024-01-03T10:00:00Z")
        self.assertEqual(
            set(rows[SAMPLE_ALICE_ID]), {"chat_id", "name", "messages", "last_activity"}
        )

    def test_csv_rows(self):
        code, out, _ = self.invoke("threads", "--db", self.db, "--format", "csv")
        self.assertEqual(code, 0)
        reader = csv.DictReader(io.StringIO(out))
        self.assertEqual(reader.fieldnames, ["chat_id", "name", "messages", "last_activity"])
        self.assertEqual(len(list(reader)), 3)

    def test_limit(self):
        _, out, _ = self.invoke("threads", "--db", self.db, "--limit", "1")
        self.assertEqual(len(json.loads(out)), 1)

    def test_empty_result_is_still_valid_json_and_csv(self):
        empty = os.path.join(self.tmpdir, "empty.sqlite")
        create_chat_db(empty)
        code, out, _ = self.invoke("threads", "--db", empty)
        self.assertEqual((code, json.loads(out)), (0, []))
        code, out, _ = self.invoke("threads", "--db", empty, "--format", "csv")
        self.assertEqual(code, 0)
        reader = csv.DictReader(io.StringIO(out))
        self.assertEqual(reader.fieldnames, ["chat_id", "name", "messages", "last_activity"])
        self.assertEqual(list(reader), [])

    def test_missing_db_exits_not_found(self):
        code, out, err = self.invoke("threads", "--db", os.path.join(self.tmpdir, "absent.sqlite"))
        self.assertEqual(code, int(ExitCode.NOT_FOUND))
        self.assertEqual(out, "")
        self.assertIn("not found", err.lower())

    def test_handler_accepts_a_plain_namespace(self):
        with capture_stdout() as out:
            code = cmd_threads(make_cli_args(db=self.db, limit=2, format="json"))
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out.getvalue())), 2)

    def test_runs_through_pipeline_pair(self):
        with patch.object(cli_main, "ListThreadsProducer", autospec=True) as producer_cls:
            with patch.object(
                cli_main, "ListThreadsProcessor", wraps=ListThreadsProcessor
            ) as processor_cls:
                code, out, _ = self.invoke("threads", "--db", self.db)
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(processor_cls.call_count, 1)
        produce = producer_cls.return_value.produce
        self.assertEqual(produce.call_count, 1)
        envelope = produce.call_args.args[0]
        self.assertTrue(envelope.ok())
        self.assertEqual(len(envelope.payload.rows), 3)

    def test_processor_cli_error_exit_code_reaches_cliapp(self):
        for code_in in (ExitCode.USAGE, ExitCode.NOT_FOUND):
            with self.subTest(code=code_in):
                failed = ResultEnvelope(
                    status="error", diagnostics={"message": "boom", "code": int(code_in)}
                )
                with patch.object(cli_main, "ListThreadsProducer", autospec=True) as producer_cls:
                    with patch.object(
                        cli_main, "ListThreadsProcessor", autospec=True
                    ) as processor_cls:
                        processor_cls.return_value.process.return_value = failed
                        code, _, err = self.invoke("threads", "--db", self.db)
                self.assertEqual(code, int(code_in))
                self.assertEqual(producer_cls.return_value.produce.call_count, 0)
                self.assertIn("boom", err)


class TestExportCommand(CliCase):
    def export(self, *extra: str) -> tuple[int, str, str]:
        return self.invoke(
            "export", "--db", self.db, "--chat", "alice", "--out-dir", self.out, *extra
        )

    def test_json_result_and_file(self):
        code, out, _ = self.export("--format", "json")
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["chat_id"], SAMPLE_ALICE_ID)
        self.assertEqual(result["messages"], 3)
        self.assertTrue(result["written"])
        self.assertFalse(result["truncated"])
        self.assertEqual(Path(result["path"]).parent, Path(self.out) / "exports")
        rows = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
        self.assertEqual(rows[0]["ts"], "2024-01-01T10:00:00Z")

    def test_markdown_default_format(self):
        _, out, _ = self.export()
        result = json.loads(out)
        self.assertEqual(result["fmt"], "md")
        self.assertTrue(result["path"].endswith(".md"))

    def test_window_flags_applied(self):
        _, out, _ = self.export(
            "--format", "json", "--since", "2024-01-02", "--until", "2024-01-02"
        )
        self.assertEqual(json.loads(out)["messages"], 1)

    def test_window_echoed_on_stderr(self):
        _, _, err = self.export("--since", "2024-01-02", "--until", "2024-01-03")
        self.assertIn("window:", err)
        self.assertIn("2024-01-02T00:00:00", err)
        self.assertIn("2024-01-04T00:00:00", err)  # date-only until is exclusive next-day

    def test_dry_run_writes_nothing(self):
        code, out, _ = self.export("--dry-run")
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["written"])
        self.assertFalse(os.path.exists(self.out))

    def test_dry_run_on_existing_file_reports_exists_and_exits_zero(self):
        self.assertEqual(self.export()[0], 0)
        code, out, _ = self.export("--dry-run")
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertTrue(result["exists"])
        self.assertFalse(result["written"])

    def test_second_export_without_overwrite_is_usage_error(self):
        self.assertEqual(self.export()[0], 0)
        code, out, err = self.export()
        self.assertEqual(code, int(ExitCode.USAGE))
        self.assertEqual(out, "")
        self.assertNotEqual(err.strip(), "")

    def test_overwrite_allows_second_export(self):
        self.export()
        self.assertEqual(self.export("--overwrite")[0], 0)

    def test_unknown_chat_exits_not_found(self):
        code, _, _ = self.invoke(
            "export", "--db", self.db, "--chat", "nobody", "--out-dir", self.out
        )
        self.assertEqual(code, int(ExitCode.NOT_FOUND))
        self.assertFalse(os.path.exists(self.out))

    def test_bad_since_exits_usage(self):
        for bad in ("3m", "20240101", "garbage"):
            with self.subTest(since=bad):
                code, _, _ = self.export("--since", bad)
                self.assertEqual(code, int(ExitCode.USAGE))
        self.assertFalse(os.path.exists(self.out))

    def test_inverted_window_exits_usage(self):
        code, _, _ = self.export("--since", "2024-02-01", "--until", "2024-01-01")
        self.assertEqual(code, int(ExitCode.USAGE))

    def test_default_location_is_under_data_home(self):
        code, out, _ = self.invoke("export", "--db", self.db, "--chat", "alice")
        self.assertEqual(code, 0)
        path = Path(json.loads(out)["path"])
        self.assertTrue(str(path).startswith(os.path.join(self.tmpdir, "data-home")))

    def test_handler_accepts_a_plain_namespace(self):
        args = make_cli_args(db=self.db, chat="alice", out_dir=self.out, format="csv")
        with capture_stdout() as out, capture_stderr():
            code = cmd_export(args)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["fmt"], "csv")

    def test_runs_through_pipeline_pair(self):
        with patch.object(cli_main, "ExportChatProducer", autospec=True) as producer_cls:
            with patch.object(
                cli_main, "ExportChatProcessor", wraps=ExportChatProcessor
            ) as processor_cls:
                code, _, _ = self.export()
        self.assertEqual(code, 0)
        self.assertEqual(processor_cls.call_count, 1)
        self.assertEqual(producer_cls.return_value.produce.call_count, 1)
        self.assertEqual(producer_cls.return_value.produce.call_args.args[0].payload.messages, 3)

    def test_usage_and_not_found_from_processor_keep_their_exit_codes(self):
        for code_in in (ExitCode.USAGE, ExitCode.NOT_FOUND):
            with self.subTest(code=code_in):
                failed = ResultEnvelope(
                    status="error", diagnostics={"message": "nope", "code": int(code_in)}
                )
                with patch.object(cli_main, "ExportChatProcessor", autospec=True) as processor_cls:
                    processor_cls.return_value.process.return_value = failed
                    code, _, _ = self.export()
                self.assertEqual(code, int(code_in))


if __name__ == "__main__":
    unittest.main(verbosity=2)
