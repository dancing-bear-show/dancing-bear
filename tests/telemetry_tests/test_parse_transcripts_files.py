"""Tests for per-file JSONL processing and the run_parse_transcripts driver.

Tests for telemetry/parse_transcripts.py.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli_errors import CLIError
from telemetry.parse_transcripts_emit import ParseResult
from telemetry.parse_transcripts_io import (
    _process_jsonl_file,
    _process_one_file,
    run_parse_transcripts,
)

# ---------------------------------------------------------------------------
# _process_jsonl_file
# ---------------------------------------------------------------------------


class TestProcessJsonlFile(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = Path(self._td.name)

    def _make_index(self) -> dict:
        return {
            "session_id": "s1",
            "project_path": "",
            "last_updated": "",
            "prompts": [],
            "bash_commands": [],
            "tool_calls": [],
            "prompt_count": 0,
            "bash_count": 0,
        }

    def _write_jsonl_file(self, name: str, records: list[dict]) -> Path:
        p = self.dir / name
        with open(p, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")
        return p

    def test_empty_file_returns_zeros(self):
        p = self.dir / "empty.jsonl"
        p.write_text("", encoding="utf-8")
        idx = self._make_index()
        prompts, bash, nbytes, _ = _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertEqual(prompts, 0)
        self.assertEqual(bash, 0)
        self.assertEqual(nbytes, 0)

    def test_user_prompt_record_extracted(self):
        p = self._write_jsonl_file(
            "s1.jsonl", [{"message": {"role": "user", "content": "Hello there"}}]
        )
        idx = self._make_index()
        prompts, _, nbytes, _ = _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertEqual(prompts, 1)
        self.assertGreater(nbytes, 0)
        self.assertEqual(idx["prompts"][0]["text"], "Hello there")

    def test_bash_command_extracted(self):
        p = self._write_jsonl_file(
            "s1.jsonl",
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "name": "Bash", "input": {"command": "echo hi"}}
                        ],
                    }
                }
            ],
        )
        idx = self._make_index()
        _, bash, _, _ = _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertEqual(bash, 1)
        self.assertIn("echo hi", idx["bash_commands"])

    def test_corrupt_line_skipped(self):
        p = self.dir / "mixed.jsonl"
        with open(p, "w", encoding="utf-8") as f:
            f.write(json.dumps({"message": {"role": "user", "content": "valid"}}) + "\n")
            f.write("NOT JSON\n")
            f.write(json.dumps({"message": {"role": "user", "content": "also valid"}}) + "\n")
        idx = self._make_index()
        prompts, _, _, _ = _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertEqual(prompts, 2)

    def test_start_offset_at_eof_skips_processing(self):
        record = {"message": {"role": "user", "content": "Hello"}}
        p = self._write_jsonl_file("s1.jsonl", [record])
        file_size = p.stat().st_size
        idx = self._make_index()
        prompts, _, nbytes, _ = _process_jsonl_file(p, file_size, idx, str(self.dir))
        self.assertEqual(prompts, 0)
        self.assertEqual(nbytes, 0)

    def test_truncated_file_reprocessed_from_start(self):
        record = {"message": {"role": "user", "content": "Hello"}}
        p = self._write_jsonl_file("s1.jsonl", [record])
        file_size = p.stat().st_size
        idx = self._make_index()
        # Offset beyond file size triggers reset-to-zero reprocess
        prompts, _, _, _ = _process_jsonl_file(p, file_size + 1000, idx, str(self.dir))
        self.assertEqual(prompts, 1)

    def test_missing_file_returns_zeros(self):
        idx = self._make_index()
        result = _process_jsonl_file(Path("/nonexistent/file.jsonl"), 0, idx, "")
        self.assertEqual(result, (0, 0, 0, 0))

    def test_blank_lines_skipped(self):
        p = self.dir / "blanks.jsonl"
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n")
            f.write("   \n")
            f.write(json.dumps({"message": {"role": "user", "content": "real"}}) + "\n")
        idx = self._make_index()
        prompts, _, _, _ = _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertEqual(prompts, 1)

    def test_non_dict_record_skipped(self):
        p = self.dir / "list.jsonl"
        with open(p, "w", encoding="utf-8") as f:
            f.write(json.dumps([1, 2, 3]) + "\n")
        idx = self._make_index()
        prompts, _, nbytes, _ = _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertEqual(prompts, 0)
        self.assertGreater(nbytes, 0)

    def test_last_updated_set_after_processing(self):
        record = {"message": {"role": "user", "content": "test"}}
        p = self._write_jsonl_file("s1.jsonl", [record])
        idx = self._make_index()
        _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertNotEqual(idx["last_updated"], "")

    def test_partial_line_at_eof_not_advanced(self):
        # Write a record without trailing newline to simulate partial write
        p = self.dir / "partial.jsonl"
        with open(p, "wb") as f:
            f.write(
                json.dumps({"message": {"role": "user", "content": "Complete"}}).encode() + b"\n"
            )
            f.write(b'{"partial": "no newline at eof"')
        idx = self._make_index()
        prompts, _, _, new_offset = _process_jsonl_file(p, 0, idx, str(self.dir))
        self.assertEqual(prompts, 1)
        # HWM should not have advanced past the complete line
        self.assertGreater(new_offset, 0)

    def test_project_path_set_in_index(self):
        record = {"message": {"role": "user", "content": "test"}}
        p = self._write_jsonl_file("sess.jsonl", [record])
        idx = self._make_index()
        _process_jsonl_file(p, 0, idx, "/my/project")
        self.assertEqual(idx["project_path"], "/my/project")


# ---------------------------------------------------------------------------
# _process_one_file
# ---------------------------------------------------------------------------


class TestProcessOneFile(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = Path(self._td.name)
        self.index_dir = self.tmpdir / "index"
        self.index_dir.mkdir()
        self.state_path = self.index_dir / ".state.json"
        self.state_path.write_text(json.dumps({}), encoding="utf-8")

    def _write_jsonl(self, name: str, records: list[dict]) -> Path:
        p = self.tmpdir / name
        with open(p, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")
        return p

    def test_happy_path_returns_ok(self):
        p = self._write_jsonl("session1.jsonl", [{"message": {"role": "user", "content": "Hello"}}])
        state: dict = {}
        result = _process_one_file(p, self.index_dir, state, self.state_path, False)
        self.assertIsInstance(result, ParseResult)
        self.assertEqual(result.session_id, "session1")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.prompts_added, 1)

    def test_no_force_skips_already_processed(self):
        record = {"message": {"role": "user", "content": "Forced"}}
        p = self._write_jsonl("force_session.jsonl", [record])
        state: dict = {str(p.resolve()): p.stat().st_size}
        result = _process_one_file(p, self.index_dir, state, self.state_path, False)
        self.assertEqual(result.status, "skipped")

    def test_force_reprocesses_from_start(self):
        record = {"message": {"role": "user", "content": "Forced"}}
        p = self._write_jsonl("force_session2.jsonl", [record])
        state: dict = {str(p.resolve()): p.stat().st_size}
        result = _process_one_file(p, self.index_dir, state, self.state_path, True)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.prompts_added, 1)

    def test_empty_file_returns_skipped(self):
        p = self.tmpdir / "empty.jsonl"
        p.write_text("", encoding="utf-8")
        state: dict = {}
        result = _process_one_file(p, self.index_dir, state, self.state_path, False)
        self.assertEqual(result.status, "skipped")

    def test_corrupted_state_entry_reprocesses(self):
        p = self._write_jsonl("sess.jsonl", [{"message": {"role": "user", "content": "Hi"}}])
        state: dict = {str(p.resolve()): "not_an_int"}
        result = _process_one_file(p, self.index_dir, state, self.state_path, False)
        self.assertEqual(result.prompts_added, 1)

    def test_index_file_created_on_disk(self):
        p = self._write_jsonl("new_sess.jsonl", [{"message": {"role": "user", "content": "Data"}}])
        state: dict = {}
        _process_one_file(p, self.index_dir, state, self.state_path, False)
        self.assertTrue((self.index_dir / "new_sess.json").exists())

    def test_state_updated_with_new_offset(self):
        p = self._write_jsonl(
            "state_sess.jsonl", [{"message": {"role": "user", "content": "Update state"}}]
        )
        state: dict = {}
        _process_one_file(p, self.index_dir, state, self.state_path, False)
        abs_path = str(p.resolve())
        self.assertIn(abs_path, state)
        self.assertGreater(state[abs_path], 0)

    def test_parse_result_bash_added(self):
        p = self._write_jsonl(
            "bash_sess.jsonl",
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}
                        ],
                    }
                }
            ],
        )
        state: dict = {}
        result = _process_one_file(p, self.index_dir, state, self.state_path, False)
        self.assertEqual(result.bash_added, 1)


# ---------------------------------------------------------------------------
# run_parse_transcripts
# ---------------------------------------------------------------------------


class TestRunParseTranscripts(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = Path(self._td.name)
        self.index_dir = self.tmpdir / "index"
        self.projects_dir = self.tmpdir / "projects"
        self.projects_dir.mkdir()

    def _write_jsonl(self, rel: str, records: list[dict]) -> Path:
        p = self.projects_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")
        return p

    def test_empty_projects_dir_returns_empty_list(self):
        results = run_parse_transcripts(
            since="all",
            projects_dir=self.projects_dir,
            index_dir=self.index_dir,
            force=False,
            limit=0,
        )
        self.assertEqual(results, [])

    def test_processes_jsonl_files(self):
        self._write_jsonl(
            "proj/session1.jsonl", [{"message": {"role": "user", "content": "Hello"}}]
        )
        results = run_parse_transcripts(
            since="all",
            projects_dir=self.projects_dir,
            index_dir=self.index_dir,
            force=False,
            limit=0,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].prompts_added, 1)

    def test_limit_applied(self):
        self._write_jsonl(
            "proj/session1.jsonl", [{"message": {"role": "user", "content": "Hello"}}]
        )
        self._write_jsonl(
            "proj/session2.jsonl", [{"message": {"role": "user", "content": "World"}}]
        )
        results = run_parse_transcripts(
            since="all",
            projects_dir=self.projects_dir,
            index_dir=self.index_dir,
            force=False,
            limit=1,
        )
        self.assertEqual(len(results), 1)

    def test_invalid_since_raises_cli_error(self):
        with self.assertRaises(CLIError):
            run_parse_transcripts(
                since="badvalue",
                projects_dir=self.projects_dir,
                index_dir=self.index_dir,
                force=False,
                limit=0,
            )

    def test_creates_index_dir(self):
        new_index = self.tmpdir / "new_index_dir"
        self.assertFalse(new_index.exists())
        run_parse_transcripts(
            since="all",
            projects_dir=self.projects_dir,
            index_dir=new_index,
            force=False,
            limit=0,
        )
        self.assertTrue(new_index.exists())

    def test_none_projects_dir_defaults_to_home_claude(self):
        # Patch Path.home in parse_transcripts_io where run_parse_transcripts reads it
        fake_home = self.tmpdir / "fakehome"
        fake_home.mkdir()
        (fake_home / ".claude" / "projects").mkdir(parents=True)
        with patch("telemetry.parse_transcripts_io.Path.home", return_value=fake_home):
            results = run_parse_transcripts(
                since="all",
                projects_dir=None,
                index_dir=self.index_dir,
                force=False,
                limit=0,
            )
        self.assertEqual(results, [])

    def test_multiple_sessions_all_processed(self):
        for i in range(3):
            self._write_jsonl(
                f"proj/session{i}.jsonl", [{"message": {"role": "user", "content": f"Message {i}"}}]
            )
        results = run_parse_transcripts(
            since="all",
            projects_dir=self.projects_dir,
            index_dir=self.index_dir,
            force=False,
            limit=0,
        )
        self.assertEqual(len(results), 3)


if __name__ == "__main__":
    unittest.main()
