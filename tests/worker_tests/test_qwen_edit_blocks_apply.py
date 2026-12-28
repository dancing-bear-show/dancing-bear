"""Tests for the qwen_patch edit-block path (worker.qwen_edits): applying
parsed SEARCH/REPLACE blocks to file contents in memory.

Pure functions only, so no git, network, queue or output directory is touched.
"""

from __future__ import annotations

import unittest

from tests.worker_tests.qwen_edit_blocks_helpers import _outcome
from tests.worker_tests.qwen_fixtures import BLANK_LINE, edit_block
from worker import qwen_edits


class ApplyEditBlocksTests(unittest.TestCase):
    FILES = {"src/a.py": "one\ntwo\nthree\n", "src/b.py": "alpha\nbeta"}

    def _apply(self, text: str, files: dict[str, str] | None = None) -> dict[str, str]:
        return qwen_edits.apply_edit_blocks(
            qwen_edits.parse_edit_blocks(text), dict(files or self.FILES)
        )

    def _apply_outcome(self, text: str, files: dict[str, str] | None = None) -> str:
        return _outcome(self._apply, text, files)

    def test_single_edit_returns_only_the_changed_file(self) -> None:
        self.assertEqual(
            self._apply(edit_block("src/a.py", "two", "TWO")), {"src/a.py": "one\nTWO\nthree\n"}
        )

    def test_edits_across_files(self) -> None:
        text = edit_block("src/a.py", "one", "ONE") + edit_block("src/b.py", "alpha", "ALPHA")

        self.assertEqual(
            self._apply(text), {"src/a.py": "ONE\ntwo\nthree\n", "src/b.py": "ALPHA\nbeta"}
        )

    def test_blocks_apply_sequentially_to_current_content(self) -> None:
        text = edit_block("src/a.py", "two", "2a\n2b") + edit_block("src/a.py", "2b\nthree", "end")

        self.assertEqual(self._apply(text), {"src/a.py": "one\n2a\nend\n"})

    def test_search_that_only_existed_before_an_earlier_edit_is_not_found(self) -> None:
        text = edit_block("src/a.py", "two", "TWO") + edit_block("src/a.py", "two", "again")

        self.assertEqual(self._apply_outcome(text), qwen_edits.EDIT_NOT_FOUND_OUTCOME)

    def test_final_newline_state_is_preserved(self) -> None:
        cases = (
            (edit_block("src/b.py", "beta", "BETA"), "alpha\nBETA"),
            (edit_block("src/b.py", "beta", "BETA\ngamma"), "alpha\nBETA\ngamma"),
            (edit_block("src/b.py", "alpha", "ALPHA"), "ALPHA\nbeta"),
            (edit_block("src/a.py", "three", "3\n4"), "one\ntwo\n3\n4\n"),
        )
        for text, expected in cases:
            with self.subTest(expected=expected):
                [(_, content)] = self._apply(text).items()
                self.assertEqual(content, expected)

    def test_an_empty_replace_deletes_lines(self) -> None:
        """An empty REPLACE body removes the SEARCH lines; the final-newline
        state still holds (no newline after the new last line of src/b.py)."""
        cases = (
            ("src/b.py", "beta", {"src/b.py": "alpha"}),
            ("src/a.py", "two", {"src/a.py": "one\nthree\n"}),
            ("src/a.py", "one\ntwo\nthree", {"src/a.py": ""}),
        )
        for path, search, expected in cases:
            with self.subTest(path=path, search=search):
                text = f"FILE: {path}\n<<<<<<< SEARCH\n{search}\n=======\n>>>>>>> REPLACE\n"
                self.assertEqual(self._apply(text), expected)

    def test_whole_line_blank_search_matches_a_blank_line(self) -> None:
        files = {"src/c.py": "a\n\nb\n"}

        self.assertEqual(
            self._apply(edit_block("src/c.py", BLANK_LINE, "x"), files), {"src/c.py": "a\nx\nb\n"}
        )

    def test_path_spellings_that_normalise_to_an_input_are_accepted(self) -> None:
        for path in ("./src/a.py", "src//a.py", "`src/a.py`", "src/x/../a.py"):
            with self.subTest(path=path):
                self.assertEqual(
                    self._apply(edit_block(path, "one", "1")), {"src/a.py": "1\ntwo\nthree\n"}
                )

    def test_exact_backticked_input_name_is_matched_before_normalisation(self) -> None:
        """An input literally named `src/a.py` (backticks and all) is a
        distinct file from src/a.py. Both are accepted as inputs, and a FILE
        line naming one must never touch the other - the whole point of
        resolving the exact raw path before falling back to markdown
        normalisation."""
        files = {"`src/a.py`": "backticked\n", "src/a.py": "plain\n"}

        backticked = self._apply(edit_block("`src/a.py`", "backticked", "BACKTICKED"), files)
        self.assertEqual(backticked, {"`src/a.py`": "BACKTICKED\n"})

        plain = self._apply(edit_block("src/a.py", "plain", "PLAIN"), files)
        self.assertEqual(plain, {"src/a.py": "PLAIN\n"})

    def test_exact_quoted_input_name_is_matched_before_normalisation(self) -> None:
        """Same collision, via a leading/trailing double-quote instead of
        backticks."""
        files = {'"src/a.py"': "quoted\n", "src/a.py": "plain\n"}

        quoted = self._apply(edit_block('"src/a.py"', "quoted", "QUOTED"), files)
        self.assertEqual(quoted, {'"src/a.py"': "QUOTED\n"})

        plain = self._apply(edit_block("src/a.py", "plain", "PLAIN"), files)
        self.assertEqual(plain, {"src/a.py": "PLAIN\n"})

    def test_fallback_normalisation_still_applies_when_unambiguous(self) -> None:
        """With only the plain name as an input, a decorated FILE spelling
        still resolves via the markdown-normalisation fallback."""
        files = {"src/a.py": "one\ntwo\nthree\n"}
        for path in ("`src/a.py`", "./src/a.py"):
            with self.subTest(path=path):
                self.assertEqual(
                    self._apply(edit_block(path, "one", "1"), files),
                    {"src/a.py": "1\ntwo\nthree\n"},
                )

    def test_ambiguous_fallback_normalisation_is_rejected(self) -> None:
        """Two inputs that both normalise to the same name, with a raw FILE
        value that matches neither exactly, cannot be resolved to a single
        target and must be rejected rather than silently picking one."""
        files = {"`src/a.py`": "backticked\n", '"src/a.py"': "quoted\n"}

        self.assertEqual(
            self._apply_outcome(edit_block("./src/a.py", "x", "y"), files),
            qwen_edits.EDIT_AMBIGUOUS_OUTCOME,
        )

    def test_paths_outside_the_inputs_are_refused(self) -> None:
        for path in (
            "",
            "src/c.py",
            "SRC/a.py",
            "/src/a.py",
            "../src/a.py",
            "src\\a.py",
            "a.py",
            ".",
            "src/a.py/..",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    self._apply_outcome(edit_block(path, "one", "1")),
                    qwen_edits.EDIT_OUTSIDE_INPUTS_OUTCOME,
                )

    def test_absolute_path_of_an_input_is_refused(self) -> None:
        """The prompt never shows the root, so a model that invents one is off-script."""
        self.assertEqual(
            self._apply_outcome(edit_block("/Users/someone/repo/src/a.py", "one", "1")),
            qwen_edits.EDIT_OUTSIDE_INPUTS_OUTCOME,
        )

    def test_search_not_in_file_is_not_found(self) -> None:
        for search in ("four", "one\nthree", "one ", " one", "two\nthree\n"):
            with self.subTest(search=search):
                self.assertEqual(
                    self._apply_outcome(edit_block("src/a.py", search, "x")),
                    qwen_edits.EDIT_NOT_FOUND_OUTCOME,
                )

    def test_search_matching_twice_is_ambiguous(self) -> None:
        files = {"src/d.py": "x = 1\ny = 2\nx = 1\n"}

        self.assertEqual(
            self._apply_outcome(edit_block("src/d.py", "x = 1", "x = 3"), files),
            qwen_edits.EDIT_AMBIGUOUS_OUTCOME,
        )
        self.assertEqual(
            self._apply(edit_block("src/d.py", "x = 1\ny = 2", "x = 3\ny = 2"), files),
            {"src/d.py": "x = 3\ny = 2\nx = 1\n"},
        )

    def test_empty_search_is_ambiguous_never_an_insert(self) -> None:
        text = "FILE: src/a.py\n<<<<<<< SEARCH\n=======\nheader\n>>>>>>> REPLACE\n"
        for files in (self.FILES, {"src/a.py": ""}):
            with self.subTest(files=files):
                self.assertEqual(
                    self._apply_outcome(text, files), qwen_edits.EDIT_AMBIGUOUS_OUTCOME
                )

    # A response meant to SEARCH "Title\n=======\nold body" but cut off before
    # its real divider parses as SEARCH "Title", REPLACE "old body".
    TRUNCATED_UNDERLINE = (
        "FILE: docs/x.rst\n<<<<<<< SEARCH\nTitle\n=======\nold body\n>>>>>>> REPLACE\n"
    )
    RST_FILE = {"docs/x.rst": "Title\n=======\nold body\nmore\n"}

    def test_match_followed_by_a_bare_divider_is_malformed(self) -> None:
        self.assertEqual(
            self._apply_outcome(self.TRUNCATED_UNDERLINE, self.RST_FILE),
            qwen_edits.EDIT_MALFORMED_OUTCOME,
        )
        self.assertEqual(
            _outcome(qwen_edits.edits_to_diff, self.TRUNCATED_UNDERLINE, dict(self.RST_FILE)),
            qwen_edits.EDIT_MALFORMED_OUTCOME,
        )

    def test_match_followed_by_a_bare_divider_with_trailing_whitespace_is_malformed(self) -> None:
        files = {"docs/x.rst": "Title\n======= \nold body\nmore\n"}

        self.assertEqual(
            self._apply_outcome(self.TRUNCATED_UNDERLINE, files), qwen_edits.EDIT_MALFORMED_OUTCOME
        )

    def test_match_followed_by_an_indented_divider_applies(self) -> None:
        files = {"docs/x.rst": "Title\n  =======\nbody\n"}

        self.assertEqual(
            self._apply(edit_block("docs/x.rst", "Title", "TITLE"), files),
            {"docs/x.rst": "TITLE\n  =======\nbody\n"},
        )

    def test_divider_elsewhere_in_the_file_does_not_block_an_edit(self) -> None:
        cases = (
            ("old body", "new body", "Title\n=======\nnew body\nmore\n"),
            ("more", "MORE", "Title\n=======\nold body\nMORE\n"),
        )
        for search, replace, expected in cases:
            with self.subTest(search=search):
                self.assertEqual(
                    self._apply(edit_block("docs/x.rst", search, replace), self.RST_FILE),
                    {"docs/x.rst": expected},
                )

    def test_edits_that_change_nothing_are_no_change(self) -> None:
        cases = (
            edit_block("src/a.py", "two", "two"),
            edit_block("src/a.py", "two", "2") + edit_block("src/a.py", "2", "two"),
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(self._apply_outcome(text), qwen_edits.NO_CHANGE_OUTCOME)

    def test_inputs_are_not_mutated(self) -> None:
        files = dict(self.FILES)

        qwen_edits.apply_edit_blocks(
            qwen_edits.parse_edit_blocks(edit_block("src/a.py", "two", "TWO")), files
        )

        self.assertEqual(files, self.FILES)


if __name__ == "__main__":
    unittest.main()
