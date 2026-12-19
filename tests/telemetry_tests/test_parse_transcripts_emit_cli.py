"""Tests for row emission, token estimates and the parse-transcripts CLI.

Tests for telemetry/parse_transcripts.py.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from telemetry.parse_transcripts_emit import _emit_rows, _token_estimate


def _run_main(argv: list[str]) -> tuple[int, str]:
    """Invoke telemetry main(argv) and return (rc, stdout)."""
    from telemetry.cli_sessions import main

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(argv)
    return rc, buf.getvalue()


# ---------------------------------------------------------------------------
# _token_estimate
# ---------------------------------------------------------------------------


class TestTokenEstimate(unittest.TestCase):
    def test_divides_len_by_4(self):
        self.assertEqual(_token_estimate("abcd"), 1)

    def test_minimum_is_1(self):
        self.assertEqual(_token_estimate(""), 1)
        self.assertEqual(_token_estimate("a"), 1)

    def test_longer_text(self):
        text = "a" * 100
        self.assertEqual(_token_estimate(text), 25)


# ---------------------------------------------------------------------------
# _emit_rows
# ---------------------------------------------------------------------------


class TestEmitRows(unittest.TestCase):
    def test_json_output(self):
        import io

        rows = [{"a": 1, "b": "x"}]
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            _emit_rows(rows, fmt="json")
        output = buf.getvalue()
        parsed = json.loads(output)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["a"], 1)

    def test_table_output_has_header_and_data(self):
        import io

        rows = [{"session_id": "abc123", "status": "ok"}]
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            _emit_rows(rows, fmt="table")
        output = buf.getvalue()
        self.assertIn("session_id", output)
        self.assertIn("abc123", output)

    def test_empty_table_no_output(self):
        import io

        buf = io.StringIO()
        with patch("sys.stdout", buf):
            _emit_rows([], fmt="table")
        self.assertEqual(buf.getvalue(), "")

    def test_table_renders_falsy_values_not_blanks(self):
        """0 and False are data, not absence — only None renders empty.

        `str(value or "")` blanks every falsy value, so a count of 0 printed as
        an empty cell while the JSON path still emitted 0. The two formats must
        agree on what the row contains.
        """
        import io

        rows = [{"count": 0, "flag": False, "missing": None, "name": "x"}]
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            _emit_rows(rows, fmt="table")
        data_line = buf.getvalue().splitlines()[-1]
        self.assertIn("0", data_line)
        self.assertIn("False", data_line)
        self.assertIn("x", data_line)

    def test_table_renders_none_as_empty(self):
        """A null value is absence and renders blank rather than "None"."""
        import io

        rows = [{"only": None}]
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            _emit_rows(rows, fmt="table")
        data_line = buf.getvalue().splitlines()[-1]
        self.assertNotIn("None", data_line)
        self.assertEqual(data_line.strip(), "")

    def test_custom_headers_limit_columns(self):
        import io

        rows = [{"a": 1, "b": 2, "c": 3}]
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            _emit_rows(rows, fmt="table", headers=["a", "b"])
        output = buf.getvalue()
        self.assertIn("a", output)
        # 'c' should not appear if only a and b are specified as headers
        self.assertNotIn("c", output)

    def test_table_separator_line_present(self):
        import io

        rows = [{"col": "val"}]
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            _emit_rows(rows, fmt="table")
        output = buf.getvalue()
        self.assertIn("-", output)


# ---------------------------------------------------------------------------
# parse-transcripts CLI command (via main())
# ---------------------------------------------------------------------------


class TestParseTranscriptsCli(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = Path(self._td.name)
        self.projects_dir = self.tmpdir / "projects"
        self.projects_dir.mkdir()
        self.index_dir = self.tmpdir / "index"

    def _write_jsonl(self, rel: str, records: list[dict]) -> Path:
        p = self.projects_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")
        return p

    def test_cli_no_sessions_message(self):
        rc, out = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
            ]
        )
        self.assertEqual(rc, 0)
        self.assertIn("No sessions processed", out)

    def test_cli_json_format(self):
        self._write_jsonl("proj/s1.jsonl", [{"message": {"role": "user", "content": "Hello"}}])
        rc, out = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
                "--format",
                "json",
            ]
        )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        self.assertIn("session_id", data[0])

    def test_cli_table_format(self):
        self._write_jsonl("proj/s2.jsonl", [{"message": {"role": "user", "content": "World"}}])
        rc, out = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
                "--format",
                "table",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertIn("session_id", out)

    def test_cli_invalid_since_exits_1(self):
        rc, _ = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
                "--since",
                "badvalue",
            ]
        )
        self.assertEqual(rc, 1)

    def test_cli_force_flag(self):
        self._write_jsonl("proj/s3.jsonl", [{"message": {"role": "user", "content": "Force me"}}])
        rc, out = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
                "--force",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertIn("s3", out)
        self.assertIn("ok", out)

    def test_cli_limit_flag(self):
        self._write_jsonl("proj/s4.jsonl", [{"message": {"role": "user", "content": "Limit one"}}])
        self._write_jsonl("proj/s5.jsonl", [{"message": {"role": "user", "content": "Limit two"}}])
        rc, out = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
                "--limit",
                "1",
                "--format",
                "json",
            ]
        )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(len(data), 1)

    def test_cli_since_7d_excludes_files_older_than_window(self):
        recent = self._write_jsonl(
            "proj/recent.jsonl", [{"message": {"role": "user", "content": "In window"}}]
        )
        stale = self._write_jsonl(
            "proj/stale.jsonl", [{"message": {"role": "user", "content": "Out of window"}}]
        )
        now = time.time()
        os.utime(recent, (now, now))
        old = now - (30 * 86400)
        os.utime(stale, (old, old))

        rc, out = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
                "--since",
                "7d",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertIn("recent", out)
        self.assertNotIn("stale", out)

    def test_cli_since_reports_nothing_when_all_files_are_stale(self):
        stale = self._write_jsonl(
            "proj/stale_only.jsonl", [{"message": {"role": "user", "content": "Out of window"}}]
        )
        old = time.time() - (30 * 86400)
        os.utime(stale, (old, old))

        rc, out = _run_main(
            [
                "parse-transcripts",
                "--projects-dir",
                str(self.projects_dir),
                "--index-dir",
                str(self.index_dir),
                "--since",
                "7d",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertIn("No sessions processed", out)


if __name__ == "__main__":
    unittest.main()
