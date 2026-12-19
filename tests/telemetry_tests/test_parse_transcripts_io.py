"""Tests for transcript I/O helpers: JSON loading, since-window, file discovery and session index.

Tests for telemetry/parse_transcripts.py.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from core.cli_errors import CLIError
from telemetry.parse_transcripts_io import (
    _find_jsonl_files,
    _load_json_nullable,
    _load_or_init_session_index,
    _parse_since_window,
    _safe_mtime,
    _session_id_from_path,
)

# ---------------------------------------------------------------------------
# _load_json_nullable
# ---------------------------------------------------------------------------


class TestLoadJsonNullable(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = Path(self._td.name)

    def test_returns_dict_for_valid_json(self):
        p = self.tmpdir / "valid.json"
        p.write_text(json.dumps({"key": "val"}), encoding="utf-8")
        result = _load_json_nullable(p)
        self.assertEqual(result, {"key": "val"})

    def test_returns_none_for_missing_file(self):
        result = _load_json_nullable(Path("/nonexistent/path.json"))
        self.assertIsNone(result)

    def test_returns_none_for_invalid_json(self):
        p = self.tmpdir / "bad.json"
        p.write_text("not json", encoding="utf-8")
        result = _load_json_nullable(p)
        self.assertIsNone(result)

    def test_returns_none_for_non_dict_json(self):
        p = self.tmpdir / "list.json"
        p.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        result = _load_json_nullable(p)
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# _parse_since_window
# ---------------------------------------------------------------------------


class TestParseSinceWindow(unittest.TestCase):
    def test_all_returns_none(self):
        result = _parse_since_window("all")
        self.assertIsNone(result)

    def test_all_case_insensitive(self):
        result = _parse_since_window("ALL")
        self.assertIsNone(result)

    def test_7d_returns_datetime(self):
        result = _parse_since_window("7d")
        self.assertIsInstance(result, datetime)

    def test_30d_returns_datetime(self):
        result = _parse_since_window("30d")
        self.assertIsInstance(result, datetime)

    def test_1h_returns_datetime(self):
        result = _parse_since_window("1h")
        self.assertIsInstance(result, datetime)

    def test_bare_integer_raises_cli_error(self):
        with self.assertRaises(CLIError):
            _parse_since_window("100")

    def test_float_prefix_raises_cli_error(self):
        with self.assertRaises(CLIError):
            _parse_since_window("1.5d")

    def test_unknown_suffix_raises_cli_error(self):
        with self.assertRaises(CLIError):
            _parse_since_window("7x")

    def test_empty_string_raises_cli_error(self):
        with self.assertRaises(CLIError):
            _parse_since_window("")


# ---------------------------------------------------------------------------
# _find_jsonl_files
# ---------------------------------------------------------------------------


class TestFindJsonlFiles(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.projects_dir = Path(self._td.name)

    def _write_jsonl(self, rel_path: str, content: str = '{"type":"user"}\n') -> Path:
        p = self.projects_dir / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_returns_empty_when_dir_missing(self):
        missing = Path("/nonexistent/projects")
        result = _find_jsonl_files(missing, None)
        self.assertEqual(result, [])

    def test_finds_jsonl_files(self):
        self._write_jsonl("project-a/session1.jsonl")
        self._write_jsonl("project-b/session2.jsonl")
        result = _find_jsonl_files(self.projects_dir, None)
        self.assertEqual(len(result), 2)

    def test_ignores_non_jsonl_files(self):
        self._write_jsonl("project-a/session1.jsonl")
        (self.projects_dir / "project-a" / "readme.txt").write_text("x")
        result = _find_jsonl_files(self.projects_dir, None)
        self.assertEqual(len(result), 1)

    def test_since_future_cutoff_excludes_all_files(self):
        self._write_jsonl("project-a/session1.jsonl")
        future = datetime(2099, 1, 1, tzinfo=UTC)
        result = _find_jsonl_files(self.projects_dir, future)
        self.assertEqual(result, [])

    def test_since_none_returns_all(self):
        self._write_jsonl("project-a/session1.jsonl")
        result = _find_jsonl_files(self.projects_dir, None)
        self.assertEqual(len(result), 1)

    def test_empty_dir_returns_empty(self):
        result = _find_jsonl_files(self.projects_dir, None)
        self.assertEqual(result, [])


# ---------------------------------------------------------------------------
# _session_id_from_path
# ---------------------------------------------------------------------------


class TestSessionIdFromPath(unittest.TestCase):
    def test_stem_extracted(self):
        p = Path("/some/dir/my-session-id.jsonl")
        self.assertEqual(_session_id_from_path(p), "my-session-id")

    def test_complex_stem(self):
        p = Path("/projects/-Users-me-proj/abcdef123456.jsonl")
        self.assertEqual(_session_id_from_path(p), "abcdef123456")


# ---------------------------------------------------------------------------
# _safe_mtime
# ---------------------------------------------------------------------------


class TestSafeMtime(unittest.TestCase):
    def test_returns_mtime_for_existing_file(self):
        with tempfile.NamedTemporaryFile() as f:
            result = _safe_mtime(Path(f.name))
        self.assertGreater(result, 0.0)

    def test_returns_0_for_missing_file(self):
        result = _safe_mtime(Path("/nonexistent/file.txt"))
        self.assertEqual(result, 0.0)


# ---------------------------------------------------------------------------
# _load_or_init_session_index
# ---------------------------------------------------------------------------


class TestLoadOrInitSessionIndex(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.index_dir = Path(self._td.name)

    def test_returns_fresh_index_when_missing(self):
        idx = _load_or_init_session_index(self.index_dir, "new-session")
        self.assertEqual(idx["session_id"], "new-session")
        self.assertEqual(idx["prompts"], [])
        self.assertEqual(idx["bash_commands"], [])
        self.assertEqual(idx["tool_calls"], [])
        self.assertEqual(idx["prompt_count"], 0)
        self.assertEqual(idx["bash_count"], 0)

    def test_loads_existing_index(self):
        data = {
            "session_id": "existing",
            "project_path": "/foo",
            "last_updated": "2026-01-01",
            "prompts": [{"text": "hi"}],
            "bash_commands": ["ls"],
            "tool_calls": [],
            "prompt_count": 1,
            "bash_count": 1,
        }
        (self.index_dir / "existing.json").write_text(json.dumps(data), encoding="utf-8")
        idx = _load_or_init_session_index(self.index_dir, "existing")
        self.assertEqual(idx["session_id"], "existing")
        self.assertEqual(len(idx["prompts"]), 1)

    def test_corrupted_count_coerced_to_list_len(self):
        data = {
            "session_id": "s1",
            "project_path": "",
            "last_updated": "",
            "prompts": [{"text": "hi"}],
            "bash_commands": [],
            "tool_calls": [],
            "prompt_count": "NOT_AN_INT",
            "bash_count": "ALSO_BAD",
        }
        (self.index_dir / "s1.json").write_text(json.dumps(data), encoding="utf-8")
        idx = _load_or_init_session_index(self.index_dir, "s1")
        self.assertEqual(idx["prompt_count"], 1)
        self.assertEqual(idx["bash_count"], 0)

    def test_missing_list_fields_initialized(self):
        data = {"session_id": "s2", "project_path": "", "last_updated": ""}
        (self.index_dir / "s2.json").write_text(json.dumps(data), encoding="utf-8")
        idx = _load_or_init_session_index(self.index_dir, "s2")
        self.assertIsInstance(idx["prompts"], list)
        self.assertIsInstance(idx["bash_commands"], list)
        self.assertIsInstance(idx["tool_calls"], list)

    def test_numeric_count_coerced_from_valid_value(self):
        data = {
            "session_id": "s3",
            "project_path": "",
            "last_updated": "",
            "prompts": [{"text": "a"}, {"text": "b"}],
            "bash_commands": ["cmd1"],
            "tool_calls": [],
            "prompt_count": 2,
            "bash_count": 1,
        }
        (self.index_dir / "s3.json").write_text(json.dumps(data), encoding="utf-8")
        idx = _load_or_init_session_index(self.index_dir, "s3")
        self.assertEqual(idx["prompt_count"], 2)
        self.assertEqual(idx["bash_count"], 1)


if __name__ == "__main__":
    unittest.main()
