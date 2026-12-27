"""CLI tests for the attachments and summarize commands."""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from core.cli_errors import ExitCode
from tests.fixtures import capture_stderr, capture_stdout
from tests.whatsapp_tests.cli.shared_fixtures import OLLAMA_PATH, CliCase
from tests.whatsapp_tests.fixtures import build_sample_db, make_cli_args
from tests.worker_tests.helpers import QueueRootIsolationMixin
from whatsapp import attachments as attachments_mod
from whatsapp.cli import main as cli_main
from whatsapp.cli.main import cmd_attachments, cmd_summarize
from whatsapp.pipeline import ListAttachmentsProcessor, SummarizeChatProcessor
from worker import queue_ops
from worker.qwen.contract import DEFAULT_MODEL_TAG


class TestAttachmentsCommand(CliCase):
    def attachments(self, *extra: str) -> tuple[int, str, str]:
        return self.invoke(
            "attachments", "--db", self.db, "--chat", "alice", "--since", "2024-01-01", *extra
        )

    def test_listing_json(self):
        self.add_media()
        code, out, _ = self.attachments()
        self.assertEqual(code, 0)
        rows = {r["message_id"]: r for r in json.loads(out)}
        self.assertEqual(rows[101]["status"], "present")
        self.assertEqual(rows[102]["status"], "missing")
        self.assertEqual(
            set(rows[101]), {"message_id", "ts", "sender", "local_path", "status", "size"}
        )

    def test_since_is_required(self):
        self.add_media()
        with self.assertRaises(SystemExit) as ctx:
            self.invoke("attachments", "--db", self.db, "--chat", "alice")
        self.assertEqual(ctx.exception.code, int(ExitCode.USAGE))

    def test_empty_listing_is_valid_json_and_csv_header(self):
        code, out, _ = self.attachments()
        self.assertEqual((code, json.loads(out)), (0, []))
        code, out, _ = self.attachments("--format", "csv")
        reader = csv.DictReader(io.StringIO(out))
        self.assertEqual(
            reader.fieldnames, ["message_id", "ts", "sender", "local_path", "status", "size"]
        )
        self.assertEqual(list(reader), [])

    def test_schema_absent_exits_usage(self):
        plain = os.path.join(self.tmpdir, "plain.sqlite")
        build_sample_db(plain)
        code, _, err = self.invoke(
            "attachments", "--db", plain, "--chat", "alice", "--since", "2024-01-01"
        )
        self.assertEqual(code, int(ExitCode.USAGE))
        self.assertIn("ZWAMEDIAITEM", err)

    def test_unknown_chat_exits_not_found(self):
        code, _, _ = self.invoke(
            "attachments", "--db", self.db, "--chat", "nobody", "--since", "2024-01-01"
        )
        self.assertEqual(code, int(ExitCode.NOT_FOUND))

    def test_extract_to_without_apply_writes_nothing(self):
        self.add_media()
        dest = Path(self.tmpdir) / "extracted"
        code, out, _ = self.attachments("--extract-to", str(dest))
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual({r["message_id"] for r in doc["attachments"]}, {101, 102})
        statuses = {r["message_id"]: r["status"] for r in doc["extraction"]}
        self.assertEqual(statuses, {101: "planned", 102: "skipped-missing"})
        self.assertFalse(dest.exists())

    def test_extract_to_json_is_one_mapping_with_both_keys(self):
        self.add_media()
        _, out, _ = self.attachments("--extract-to", str(Path(self.tmpdir) / "x"))
        doc = json.loads(out)
        self.assertEqual(sorted(doc), ["attachments", "extraction"])
        self.assertEqual(set(doc["extraction"][0]), {"message_id", "source", "dest", "status"})

    def test_extract_to_yaml_parses_to_the_same_mapping(self):
        self.add_media()
        dest = str(Path(self.tmpdir) / "x")
        _, json_out, _ = self.attachments("--extract-to", dest)
        _, yaml_out, _ = self.attachments("--extract-to", dest, "--format", "yaml")
        self.assertEqual(yaml.safe_load(yaml_out), json.loads(json_out))

    def test_extract_to_csv_has_exactly_one_header_row(self):
        self.add_media()
        _, out, _ = self.attachments(
            "--extract-to", str(Path(self.tmpdir) / "x"), "--format", "csv"
        )
        reader = csv.DictReader(io.StringIO(out))
        self.assertEqual(reader.fieldnames, ["message_id", "source", "dest", "status"])
        self.assertEqual({r["message_id"] for r in reader}, {"101", "102"})

    def test_listing_without_extract_to_stays_a_list(self):
        self.add_media()
        _, out, _ = self.attachments()
        self.assertIsInstance(json.loads(out), list)

    def test_extract_to_with_apply_copies(self):
        self.add_media()
        dest = Path(self.tmpdir) / "extracted"
        code, out, _ = self.attachments("--extract-to", str(dest), "--apply")
        self.assertEqual(code, 0)
        result = json.loads(out)["extraction"]
        self.assertEqual({r["message_id"]: r["status"] for r in result}[101], "copied")
        self.assertEqual((dest / "101_photo.jpg").read_bytes(), b"jpeg-bytes")

    def test_failed_copy_exits_one(self):
        self.add_media()
        dest = Path(self.tmpdir) / "extracted"
        with patch.object(attachments_mod, "publish_once", side_effect=PermissionError("denied")):
            code, out, _ = self.attachments("--extract-to", str(dest), "--apply")
        self.assertEqual(code, 1)
        self.assertIn("failed", out)

    def test_successful_copy_exits_zero_counterpart(self):
        self.add_media()
        code, _, _ = self.attachments("--extract-to", str(Path(self.tmpdir) / "ok"), "--apply")
        self.assertEqual(code, 0)

    def test_extract_dir_inside_media_root_exits_usage(self):
        self.add_media()
        code, _, _ = self.attachments(
            "--extract-to", str(self.container / "Message" / "Media" / "out"), "--apply"
        )
        self.assertEqual(code, int(ExitCode.USAGE))
        self.assertFalse((self.container / "Message" / "Media" / "out").exists())

    def test_handler_accepts_a_plain_namespace(self):
        self.add_media()
        args = make_cli_args(db=self.db, chat="alice", since="2024-01-01", format="json")
        with capture_stdout() as out, capture_stderr():
            code = cmd_attachments(args)
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out.getvalue())), 2)

    def test_runs_through_pipeline_pair(self):
        self.add_media()
        with patch.object(cli_main, "ListAttachmentsProducer", autospec=True) as producer_cls:
            with patch.object(
                cli_main, "ListAttachmentsProcessor", wraps=ListAttachmentsProcessor
            ) as processor_cls:
                code, _, _ = self.attachments()
        self.assertEqual(code, 0)
        self.assertEqual(processor_cls.call_count, 1)
        self.assertEqual(producer_cls.return_value.produce.call_count, 1)


class TestSummarizeCommand(QueueRootIsolationMixin, CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.setup_queue_root()

    def summarize(self, *extra: str) -> tuple[int, str, str]:
        return self.invoke(
            "summarize", "--db", self.db, "--chat", "alice", "--since", "2024-01-01", *extra
        )

    def test_no_llm_outputs_stats_only(self):
        with patch(OLLAMA_PATH, autospec=True) as probe:
            code, out, _ = self.summarize("--no-llm")
        self.assertEqual(code, 0)
        self.assertEqual(probe.call_count, 0)
        result = json.loads(out)
        self.assertEqual((result["mode"], result["reason"]), ("stats-only", "no-llm"))
        self.assertEqual(result["stats"]["messages"], 3)
        self.assertEqual(queue_ops.list_pending(), [])

    def test_since_is_required(self):
        with self.assertRaises(SystemExit) as ctx:
            self.invoke("summarize", "--db", self.db, "--chat", "alice", "--no-llm")
        self.assertEqual(ctx.exception.code, int(ExitCode.USAGE))

    def test_ollama_unavailable_falls_back_with_exit_zero_and_stderr_note(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=False):
            code, out, err = self.summarize()
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual((result["mode"], result["reason"]), ("stats-only", "ollama-unavailable"))
        self.assertIn(DEFAULT_MODEL_TAG, err)
        self.assertEqual(queue_ops.list_pending(), [])

    def test_available_queues_job_and_hints_worker(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=True):
            code, out, err = self.summarize("--model", "qwen-test:1b")
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["mode"], "queued")
        pending = queue_ops.list_pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0][1]["id"], result["job_id"])
        self.assertEqual(pending[0][1]["payload"]["model"], "qwen-test:1b")
        self.assertIn("worker", err)

    def test_dry_run_plans_and_enqueues_nothing(self):
        with patch(OLLAMA_PATH, autospec=True) as probe:
            code, out, _ = self.summarize("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(probe.call_count, 0)
        result = json.loads(out)
        self.assertEqual(result["mode"], "planned")
        self.assertIsNotNone(result["job_payload"])
        self.assertEqual(queue_ops.list_pending(), [])

    def test_enqueue_failure_exits_nonzero_without_fallback(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=True):
            with patch("worker.queue_ops.enqueue", autospec=True, side_effect=OSError("disk full")):
                code, out, _ = self.summarize()
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")

    def test_unknown_chat_exits_not_found(self):
        code, _, _ = self.invoke(
            "summarize", "--db", self.db, "--chat", "nobody", "--since", "2024-01-01", "--no-llm"
        )
        self.assertEqual(code, int(ExitCode.NOT_FOUND))

    def test_ambiguous_chat_exits_usage(self):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT INTO ZWACHATSESSION (Z_PK, ZPARTNERNAME) VALUES (50, 'Alice Other')"
            )
            conn.commit()
        finally:
            conn.close()
        code, _, err = self.summarize("--no-llm")
        self.assertEqual(code, int(ExitCode.USAGE))
        self.assertIn("Alice Other", err)

    def test_handler_accepts_a_plain_namespace(self):
        args = make_cli_args(
            db=self.db, chat="alice", since="2024-01-01", no_llm=True, format="json"
        )
        with capture_stdout() as out, capture_stderr():
            code = cmd_summarize(args)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["mode"], "stats-only")

    def test_runs_through_pipeline_pair(self):
        with patch.object(cli_main, "SummarizeChatProducer", autospec=True) as producer_cls:
            with patch.object(
                cli_main, "SummarizeChatProcessor", wraps=SummarizeChatProcessor
            ) as processor_cls:
                code, _, _ = self.summarize("--no-llm")
        self.assertEqual(code, 0)
        self.assertEqual(processor_cls.call_count, 1)
        self.assertEqual(producer_cls.return_value.produce.call_count, 1)
        outcome = producer_cls.return_value.produce.call_args.args[0].payload.outcome
        self.assertEqual(outcome.mode, "stats-only")


if __name__ == "__main__":
    unittest.main(verbosity=2)
