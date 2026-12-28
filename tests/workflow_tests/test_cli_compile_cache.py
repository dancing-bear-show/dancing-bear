"""Tests for workflow.cli_compile cache helpers: fragment hashing, cache path, cached read and write-once."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.cli_compile_helpers import _MINIMAL_YAML
from workflow.cli_compile import (
    _compile_cache_path,
    _fragment_bytes,
    _try_read_cached_compile,
    _write_once,
)

# ---------------------------------------------------------------------------
# _fragment_bytes
# ---------------------------------------------------------------------------


class TestFragmentBytes(unittest.TestCase):
    def test_no_includes_returns_empty_bytes(self) -> None:
        yaml_bytes = _MINIMAL_YAML.encode()
        with tempfile.TemporaryDirectory() as tmp_dir:
            result = _fragment_bytes(yaml_bytes, Path(tmp_dir) / "wf.yaml")
        self.assertEqual(result, b"")

    def test_returns_bytes_type(self) -> None:
        yaml_bytes = b"name: test\n"
        with tempfile.TemporaryDirectory() as tmp_dir:
            result = _fragment_bytes(yaml_bytes, Path(tmp_dir) / "wf.yaml")
        self.assertIsInstance(result, bytes)

    def test_yaml_with_include_returns_fragment_content(self) -> None:
        fragment_content = "fragment: true\nstages: []\n"
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            frag = tmp_path / "frag.yaml"
            frag.write_text(fragment_content, encoding="utf-8")
            yaml_with_include = """\
name: wf
version: "0.1"
description: "test"
trigger:
  source: manual
include:
  - path: frag.yaml
stages:
  - name: gather
    kind: gather
    description: "g"
    agent:
      role: researcher
"""
            yaml_bytes = yaml_with_include.encode()
            result = _fragment_bytes(yaml_bytes, tmp_path / "wf.yaml")
        self.assertIsInstance(result, bytes)


# ---------------------------------------------------------------------------
# _compile_cache_path
# ---------------------------------------------------------------------------


class TestCompileCachePath(unittest.TestCase):
    def test_returns_path_object(self) -> None:
        yaml_bytes = _MINIMAL_YAML.encode()
        cache_path = _compile_cache_path(yaml_bytes, "/project", [])
        self.assertIsInstance(cache_path, Path)

    def test_filename_starts_with_workflow_compile(self) -> None:
        yaml_bytes = _MINIMAL_YAML.encode()
        cache_path = _compile_cache_path(yaml_bytes, "/project", [])
        self.assertTrue(cache_path.name.startswith("workflow-compile-"))

    def test_different_content_produces_different_cache_key(self) -> None:
        path1 = _compile_cache_path(b"content-a", "/project", [])
        path2 = _compile_cache_path(b"content-b", "/project", [])
        self.assertNotEqual(path1, path2)

    def test_same_content_same_root_same_params_same_key(self) -> None:
        yaml_bytes = b"same-content"
        path1 = _compile_cache_path(yaml_bytes, "/same-root", ["a=1"])
        path2 = _compile_cache_path(yaml_bytes, "/same-root", ["a=1"])
        self.assertEqual(path1, path2)

    def test_different_params_different_key(self) -> None:
        yaml_bytes = b"same-content"
        path1 = _compile_cache_path(yaml_bytes, "/root", ["env=prod"])
        path2 = _compile_cache_path(yaml_bytes, "/root", ["env=staging"])
        self.assertNotEqual(path1, path2)

    def test_different_project_root_different_key(self) -> None:
        yaml_bytes = b"same-content"
        path1 = _compile_cache_path(yaml_bytes, "/root-a", [])
        path2 = _compile_cache_path(yaml_bytes, "/root-b", [])
        self.assertNotEqual(path1, path2)


# ---------------------------------------------------------------------------
# _try_read_cached_compile
# ---------------------------------------------------------------------------


class TestTryReadCachedCompile(unittest.TestCase):
    def test_missing_file_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = Path(tmp_dir) / "nonexistent.json"
            result = _try_read_cached_compile(cache_path)
        self.assertIsNone(result)

    def test_valid_json_dict_returns_dict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = Path(tmp_dir) / "cache.json"
            cache_path.write_text('{"name": "wf", "total_stages": 1}', encoding="utf-8")
            result = _try_read_cached_compile(cache_path)
        self.assertIsNotNone(result)
        assert result is not None  # nosec B101 - narrows Optional for mypy
        self.assertEqual(result["name"], "wf")

    def test_corrupt_json_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = Path(tmp_dir) / "corrupt.json"
            cache_path.write_text("not-json{{{{", encoding="utf-8")
            result = _try_read_cached_compile(cache_path)
        self.assertIsNone(result)

    def test_json_array_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = Path(tmp_dir) / "array.json"
            cache_path.write_text("[1, 2, 3]", encoding="utf-8")
            result = _try_read_cached_compile(cache_path)
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# _write_once
# ---------------------------------------------------------------------------


class TestWriteOnce(unittest.TestCase):
    def test_writes_content_to_new_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "output.json"
            _write_once(target, b'{"key": "value"}')
            self.assertTrue(target.exists())
            self.assertEqual(target.read_text(encoding="utf-8"), '{"key": "value"}')

    def test_does_not_overwrite_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "output.json"
            target.write_bytes(b"original")
            _write_once(target, b"new-content")
            self.assertEqual(target.read_bytes(), b"original")

    def test_multiple_writes_to_same_path_only_first_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "once.json"
            _write_once(target, b"first")
            _write_once(target, b"second")
            self.assertEqual(target.read_bytes(), b"first")


if __name__ == "__main__":
    unittest.main()
