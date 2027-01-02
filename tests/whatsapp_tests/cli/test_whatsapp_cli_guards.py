"""CLI guards: positive-int limits and the --apply/--extract-to constraint."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from core.cli_errors import ExitCode
from tests.fixtures import capture_stderr, capture_stdout
from tests.whatsapp_tests.cli.shared_fixtures import CliCase
from whatsapp.cli.main import main


class TestLimitValidation(CliCase):
    """Each bounded option rejects 0, negatives and non-integers with a usage exit."""

    def _argv(self, command: str, flag: str, value: str) -> list[str]:
        argv = [command, "--db", self.db, flag, value]
        if command != "threads":
            argv += ["--chat", "alice", "--since", "2024-01-01"]
        return argv

    def assert_usage(self, command: str, flag: str, value: str, message: str) -> None:
        # argparse rejects a bad value by raising SystemExit(2) from parse_args.
        with (
            self.assertRaises(SystemExit) as raised,
            capture_stdout() as out,
            capture_stderr() as errbuf,
        ):
            main(self._argv(command, flag, value))
        err = errbuf.getvalue()
        self.assertEqual(raised.exception.code, int(ExitCode.USAGE))
        self.assertEqual(out.getvalue(), "")
        self.assertIn(f"argument {flag}", err)
        self.assertIn(message, err)

    def test_threads_limit_zero(self):
        self.assert_usage("threads", "--limit", "0", "must be >= 1")

    def test_threads_limit_negative(self):
        self.assert_usage("threads", "--limit", "-5", "must be >= 1")

    def test_threads_limit_not_an_integer(self):
        self.assert_usage("threads", "--limit", "abc", "not an integer")

    def test_export_limit_zero(self):
        self.assert_usage("export", "--limit", "0", "must be >= 1")
        self.assertFalse(os.path.exists(self.out))

    def test_attachments_limit_zero(self):
        self.assert_usage("attachments", "--limit", "0", "must be >= 1")

    def test_summarize_max_messages_zero(self):
        self.assert_usage("summarize", "--max-messages", "0", "must be >= 1")

    def test_threads_limit_one_works(self):
        code, out, _ = self.invoke("threads", "--db", self.db, "--limit", "1")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), 1)

    def test_attachments_limit_one_works(self):
        self.add_media()
        code, out, _ = self.invoke(
            "attachments", "--db", self.db, "--chat", "alice", "--since", "2024-01-01",
            "--limit", "1",
        )  # fmt: skip
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), 1)

    def test_summarize_max_messages_one_works(self):
        code, out, _ = self.invoke(
            "summarize", "--db", self.db, "--chat", "alice", "--since", "2024-01-01",
            "--max-messages", "1", "--no-llm",
        )  # fmt: skip
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["stats"]["messages"], 3)


class TestApplyRequiresExtractTo(CliCase):
    def _attachments(self, *extra: str) -> tuple[int, str, str]:
        return self.invoke(
            "attachments", "--db", self.db, "--chat", "alice", "--since", "2024-01-01", *extra
        )

    def test_apply_without_extract_to_is_a_usage_error_and_writes_nothing(self):
        self.add_media()
        before = sorted(p.name for p in Path(self.tmpdir).rglob("*"))
        code, out, err = self._attachments("--apply")
        self.assertEqual(code, int(ExitCode.USAGE))
        self.assertEqual(out, "")
        self.assertIn("--apply requires --extract-to", err)
        self.assertEqual(sorted(p.name for p in Path(self.tmpdir).rglob("*")), before)

    def test_apply_with_extract_to_copies(self):
        self.add_media()
        dest = Path(self.tmpdir) / "extracted"
        code, _, err = self._attachments("--extract-to", str(dest), "--apply")
        self.assertEqual(code, 0)
        self.assertNotIn("--apply requires", err)
        self.assertEqual((dest / "101_photo.jpg").read_bytes(), b"jpeg-bytes")


if __name__ == "__main__":
    unittest.main()
