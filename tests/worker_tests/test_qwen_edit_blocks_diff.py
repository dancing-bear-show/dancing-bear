"""Tests for the qwen_patch edit-block path (worker.qwen_edits): the locally
built unified diff.

These tests run the REAL git apply against a throwaway repository in the
test's temp dir, so nothing outside it is touched.
"""

from __future__ import annotations

import subprocess  # nosec B404 - builds throwaway git repos inside the test temp dir
import unittest
from pathlib import Path

from tests.fixtures import TempDirMixin
from tests.worker_tests.qwen_fixtures import (
    GREET_EDIT,
    GREET_ORIGINAL,
    GREET_PATH,
    REAL_GIT_APPLY_CHECK,
    edit_block,
)
from worker import qwen_edits
from worker.qwen import patchcheck as qwen_patchcheck


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607 - fixed git argv inside a test temp dir
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=False, timeout=30
    )


class BuildUnifiedDiffGitApplyTests(TempDirMixin, unittest.TestCase):
    """The locally built diff must be accepted by the REAL git apply --check,
    and applying it must produce exactly the edited content."""

    def setUp(self) -> None:
        super().setUp()
        self.repo = Path(self.tmpdir) / "repo"
        self.repo.mkdir()
        self.assertEqual(_git(self.repo, "init", "-q").returncode, 0)

    def _assert_round_trip(self, original: dict[str, str], response: str) -> str:
        for rel, text in original.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))
        updated = qwen_edits.apply_edit_blocks(qwen_edits.parse_edit_blocks(response), original)
        diff = qwen_edits.edits_to_diff(response, original)

        self.assertTrue(REAL_GIT_APPLY_CHECK(diff, self.repo), diff)
        patch = Path(self.tmpdir) / "built.patch"
        patch.write_text(diff, encoding="utf-8")
        applied = _git(self.repo, "apply", str(patch))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        for rel, text in updated.items():
            self.assertEqual((self.repo / rel).read_bytes(), text.encode("utf-8"))
        return diff

    def test_single_edit(self) -> None:
        diff = self._assert_round_trip({GREET_PATH: GREET_ORIGINAL}, GREET_EDIT)

        self.assertTrue(diff.startswith(f"--- a/{GREET_PATH}\n+++ b/{GREET_PATH}\n@@ "))

    def test_no_final_newline_edit_on_the_last_line(self) -> None:
        diff = self._assert_round_trip({"src/n.py": "a\nb\nc"}, edit_block("src/n.py", "c", "C"))

        self.assertEqual(diff.count("\\ No newline at end of file\n"), 2)

    def test_no_final_newline_edit_away_from_the_last_line(self) -> None:
        """The unchanged last line is context; it still needs the marker."""
        self._assert_round_trip({"src/n.py": "a\nb\nc"}, edit_block("src/n.py", "b", "B"))

    def test_no_final_newline_edit_far_from_the_end(self) -> None:
        lines = "\n".join(f"line {i}" for i in range(20))
        diff = self._assert_round_trip(
            {"src/n.py": lines}, edit_block("src/n.py", "line 1", "LINE 1")
        )

        self.assertNotIn("No newline", diff)

    def test_appending_after_a_last_line_without_newline(self) -> None:
        self._assert_round_trip({"src/n.py": "a\nb"}, edit_block("src/n.py", "b", "b\nc"))

    def test_multi_hunk_single_file(self) -> None:
        text = "".join(f"line {i}\n" for i in range(40))
        response = edit_block("src/m.py", "line 2", "LINE 2") + edit_block(
            "src/m.py", "line 35", "LINE 35\nextra"
        )

        diff = self._assert_round_trip({"src/m.py": text}, response)

        self.assertEqual(diff.count("\n@@ "), 2)

    def test_multiple_files_get_one_section_each(self) -> None:
        response = edit_block("src/a.py", "x", "y") + edit_block("tests/b.py", "p\nq", "q")

        diff = self._assert_round_trip(
            {"src/a.py": "x\n", "tests/b.py": "p\nq\nr", "src/c.py": "same\n"}, response
        )

        self.assertEqual(qwen_patchcheck.diff_stats(diff), (["src/a.py", "tests/b.py"], 3))
        self.assertIsNone(qwen_patchcheck.check_patch_caps(diff))

    def test_deleting_every_line(self) -> None:
        self._assert_round_trip({"src/e.py": "only\n"}, edit_block("src/e.py", "only", ""))

    def test_diff_without_the_marker_is_rejected_by_git(self) -> None:
        """Pins why the marker exists: strip it and git apply --check refuses."""
        (self.repo / "src").mkdir()
        (self.repo / "src/n.py").write_text("a\nb", encoding="utf-8")
        diff = qwen_edits.edits_to_diff(edit_block("src/n.py", "b", "B"), {"src/n.py": "a\nb"})

        self.assertFalse(
            REAL_GIT_APPLY_CHECK(diff.replace("\\ No newline at end of file\n", ""), self.repo)
        )

    def test_path_containing_a_tab_is_quoted_and_git_apply_accepts_it(self) -> None:
        rel = "src/a\tb.py"
        diff = self._assert_round_trip({rel: "x\n"}, edit_block(rel, "x", "y"))

        self.assertIn('"a/src/a\\tb.py"', diff)
        self.assertIn('"b/src/a\\tb.py"', diff)
        self.assertNotIn("a/src/a\tb.py", diff)

    def test_path_containing_a_double_quote_is_quoted_and_git_apply_accepts_it(self) -> None:
        rel = 'src/a"b.py'
        diff = self._assert_round_trip({rel: "x\n"}, edit_block(rel, "x", "y"))

        self.assertIn('"a/src/a\\"b.py"', diff)
        self.assertIn('"b/src/a\\"b.py"', diff)

    def test_path_containing_a_backslash_is_quoted_and_git_apply_accepts_it(self) -> None:
        """A backslash in the path never reaches _file_diff through an edit
        block (_resolve_edit_path refuses it, matching a real POSIX repo
        never holding such a name via this path) - build_unified_diff is
        exercised directly, as apply_edit_blocks would call it for any path
        already present in the repo-relative `files` mapping."""
        rel = "src/a\\b.py"
        path = self.repo / "src" / "a\\b.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x\n")
        original = {rel: "x\n"}
        updated = {rel: "y\n"}
        diff = qwen_edits.build_unified_diff(original, updated)

        self.assertIn('"a/src/a\\\\b.py"', diff)
        self.assertIn('"b/src/a\\\\b.py"', diff)
        self.assertTrue(REAL_GIT_APPLY_CHECK(diff, self.repo), diff)
        patch = Path(self.tmpdir) / "backslash.patch"
        patch.write_text(diff, encoding="utf-8")
        applied = _git(self.repo, "apply", str(patch))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(path.read_bytes(), b"y\n")

    def test_plain_path_is_unquoted_and_byte_identical(self) -> None:
        diff = self._assert_round_trip(
            {"src/plain.py": "x\n"}, edit_block("src/plain.py", "x", "y")
        )

        self.assertIn("--- a/src/plain.py\n", diff)
        self.assertIn("+++ b/src/plain.py\n", diff)
        self.assertNotIn('"', diff)


if __name__ == "__main__":
    unittest.main()
