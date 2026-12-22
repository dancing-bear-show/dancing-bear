"""Tests for the qwen_patch edit-block path (worker.qwen_edits): parsing
SEARCH/REPLACE blocks out of a model response, and the helpers around it.

Pure functions only, so no git, network, queue or output directory is touched.
"""

from __future__ import annotations

import unittest

from tests.worker_tests.qwen_edit_blocks_helpers import _outcome
from tests.worker_tests.qwen_fixtures import BLANK_LINE, edit_block
from worker import qwen_edits


class EditBlockHelperTests(unittest.TestCase):
    """The edit_block() test fixture itself: empty search/replace must omit
    the body line (marker lines adjacent), never emit a blank line."""

    def test_non_empty_search_and_replace_are_unchanged(self) -> None:
        self.assertEqual(
            edit_block("src/a.py", "old", "new"),
            "FILE: src/a.py\n<<<<<<< SEARCH\nold\n=======\nnew\n>>>>>>> REPLACE\n",
        )

    def test_empty_search_omits_the_search_body_line(self) -> None:
        self.assertEqual(
            edit_block("src/a.py", "", "new"),
            "FILE: src/a.py\n<<<<<<< SEARCH\n=======\nnew\n>>>>>>> REPLACE\n",
        )

    def test_empty_replace_omits_the_replace_body_line(self) -> None:
        self.assertEqual(
            edit_block("src/a.py", "old", ""),
            "FILE: src/a.py\n<<<<<<< SEARCH\nold\n=======\n>>>>>>> REPLACE\n",
        )

    def test_empty_search_and_replace_omit_both_body_lines(self) -> None:
        self.assertEqual(
            edit_block("src/a.py", "", ""),
            "FILE: src/a.py\n<<<<<<< SEARCH\n=======\n>>>>>>> REPLACE\n",
        )

    def test_blank_line_sentinel_produces_one_empty_body_line(self) -> None:
        self.assertEqual(
            edit_block("src/a.py", BLANK_LINE, "new"),
            "FILE: src/a.py\n<<<<<<< SEARCH\n\n=======\nnew\n>>>>>>> REPLACE\n",
        )


class ParseEditBlocksTests(unittest.TestCase):
    def test_single_block(self) -> None:
        [block] = qwen_edits.parse_edit_blocks(edit_block("src/a.py", "old", "new"))

        self.assertEqual(block, qwen_edits.EditBlock("src/a.py", ("old",), ("new",)))

    def test_multiple_blocks_and_files_keep_their_order(self) -> None:
        text = (
            edit_block("src/a.py", "a1", "A1")
            + edit_block("src/b.py", "b1\nb2", "")
            + edit_block("src/a.py", "a2", "A2")
        )

        blocks = qwen_edits.parse_edit_blocks(text)

        self.assertEqual(
            blocks,
            [
                qwen_edits.EditBlock("src/a.py", ("a1",), ("A1",)),
                qwen_edits.EditBlock("src/b.py", ("b1", "b2"), ()),
                qwen_edits.EditBlock("src/a.py", ("a2",), ("A2",)),
            ],
        )

    def test_fences_and_prose_around_blocks_are_ignored(self) -> None:
        text = (
            "Sure, here is the change:\n\n```python\n"
            + edit_block("src/a.py", "old", "new")
            + "```\n\nAnd a second one:\n```\n"
            + edit_block("src/b.py", "x", "y")
            + "```\n"
        )

        blocks = qwen_edits.parse_edit_blocks(text)

        self.assertEqual([b.path for b in blocks], ["src/a.py", "src/b.py"])
        self.assertEqual(blocks[0].replace, ("new",))

    def test_file_line_applies_to_every_following_block(self) -> None:
        text = "FILE: src/a.py\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n<<<<<<< SEARCH\nc\n=======\nd\n>>>>>>> REPLACE\n"

        self.assertEqual(
            [b.path for b in qwen_edits.parse_edit_blocks(text)], ["src/a.py", "src/a.py"]
        )

    def test_body_lines_are_verbatim(self) -> None:
        text = "FILE: docs/x.rst\n<<<<<<< SEARCH\n  Title  \n=======\nTitle\n>>>>>>> REPLACE\n"

        [block] = qwen_edits.parse_edit_blocks(text)

        self.assertEqual(block.search, ("  Title  ",))
        self.assertEqual(block.replace, ("Title",))

    def test_a_second_bare_divider_in_either_body_is_rejected_not_guessed(self) -> None:
        # An RST/Markdown title underline reads as "=======". Whether it sits
        # in the SEARCH body or the REPLACE body, a second bare divider line
        # makes the true divider ambiguous; the block must fail closed
        # (never silently truncate SEARCH and misapply a partial edit).
        cases = {
            "in search body": "FILE: docs/x.rst\n<<<<<<< SEARCH\nTitle\n=======\nold body\n=======\nnew body\n>>>>>>> REPLACE\n",
            "in replace body": "FILE: docs/x.rst\n<<<<<<< SEARCH\n  Title  \n=======\nTitle\n=======\n>>>>>>> REPLACE\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(
                    _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
                )

    def test_in_body_replace_marker_followed_by_the_real_closer_is_malformed(self) -> None:
        # A literal ">>>>>>> REPLACE" line inside the REPLACE body ends the
        # block early. The block's own SEARCH/REPLACE marker pairing means a
        # stray marker always follows somewhere in the response - either
        # more replacement lines and then the real closer, or the marker
        # sitting as the last replacement line with the real closer right
        # after it. Both must fail closed rather than silently drop the
        # lines the stray marker cut off.
        cases = {
            "more lines then the real closer": (
                "FILE: a.py\n<<<<<<< SEARCH\nold\n=======\nnew1\n>>>>>>> REPLACE\nnew2\n>>>>>>> REPLACE\n"
            ),
            "marker as the last replace line": (
                "FILE: a.py\n<<<<<<< SEARCH\nold\n=======\nnew1\n>>>>>>> REPLACE\n>>>>>>> REPLACE\n"
            ),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(
                    _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
                )

    def test_truncation_right_after_an_in_body_replace_marker_is_malformed(self) -> None:
        # response_text ends right after "...=======\nnew1\n>>>>>>> REPLACE\n"
        # with one more bare line ("new2") that is neither blank, a fence, a
        # FILE: line, nor the next block's SEARCH marker. That line is
        # indistinguishable from REPLACE body content whose response was
        # truncated immediately after an earlier, in-body REPLACE-shaped
        # line - it must not be read as trailing prose and dropped.
        text = "FILE: a.py\n<<<<<<< SEARCH\nold\n=======\nnew1\n>>>>>>> REPLACE\nnew2\n"

        self.assertEqual(
            _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
        )

    def test_trailing_prose_after_the_last_block_is_malformed(self) -> None:
        # The prompt asks for edit blocks ONLY. Prose after the final block,
        # even behind a fence close and a blank line, cannot be told apart
        # from REPLACE lines left behind by a truncated in-body marker.
        text = (
            "```python\n"
            + edit_block("src/a.py", "old", "new")
            + "```\n\nLet me know if you need anything else!\n"
        )

        self.assertEqual(
            _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
        )

    # A REPLACE body whose first line after "new1" is a literal
    # ">>>>>>> REPLACE" line, truncated before its real closer.
    IN_BODY_MARKER = "FILE: a.py\n<<<<<<< SEARCH\nold\n=======\nnew1\n>>>>>>> REPLACE\n"

    def test_truncation_after_an_in_body_marker_then_a_blank_line_is_malformed(self) -> None:
        text = self.IN_BODY_MARKER + "\nnew2"

        self.assertEqual(
            _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
        )
        files = {"a.py": "old\n"}
        self.assertEqual(
            _outcome(qwen_edits.edits_to_diff, text, files), qwen_edits.EDIT_MALFORMED_OUTCOME
        )
        self.assertEqual(files, {"a.py": "old\n"})

    def test_truncation_residue_anywhere_after_the_last_block_is_malformed(self) -> None:
        cases = {
            "several blank lines": self.IN_BODY_MARKER + "\n\n\nnew2\n",
            "text two lines later": self.IN_BODY_MARKER + "\n\nnew2\nnew3",
            "after a fence close": self.IN_BODY_MARKER + "```\n\nnew2\n",
            "a FILE: line": self.IN_BODY_MARKER + "\nFILE: b.py\n",
            "after a second block": edit_block("b.py", "x", "y") + self.IN_BODY_MARKER + "\nnew2\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(
                    _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
                )

    def test_info_string_fence_after_the_last_block_is_malformed(self) -> None:
        # A response truncated right after an in-body ">>>>>>> REPLACE" can
        # end with an OPENING-shaped fence like "```python" - the model
        # closing what it thinks is a fresh code block. Only a BARE closing
        # fence (no info string) is safe there; "```python" must fail closed
        # like any other truncation residue, not be accepted as a fence
        # close. The blank line right after REPLACE keeps
        # _is_unstructured_line_after_replace satisfied, so this exercises
        # _is_truncation_residue specifically.
        text = self.IN_BODY_MARKER + "\n```python\n"

        self.assertEqual(
            _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
        )
        files = {"a.py": "old\n"}
        self.assertEqual(
            _outcome(qwen_edits.edits_to_diff, text, files), qwen_edits.EDIT_MALFORMED_OUTCOME
        )
        self.assertEqual(files, {"a.py": "old\n"})

    def test_info_string_fence_directly_after_a_non_final_replace_is_malformed(self) -> None:
        # Same truncation shape as above, but the in-body marker belongs to a
        # non-final block, so the guard under test is
        # _is_unstructured_line_after_replace rather than
        # _is_truncation_residue: an "```python" line immediately after a
        # REPLACE marker, followed by another block, must still be rejected
        # rather than read as a legitimate fence close.
        text = self.IN_BODY_MARKER + "```python\n" + edit_block("b.py", "x", "y")

        self.assertEqual(
            _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
        )

    def test_blank_lines_and_fences_after_the_last_block_still_parse(self) -> None:
        body = edit_block("src/a.py", "old", "new")
        cases = {
            "ends at the closer": body.rstrip("\n"),
            "ends at the closer newline": body,
            "blank lines": body + "\n\n  \n",
            "closing fence": "```\n" + body + "```",
            "closing fence then blank lines": "```python\n" + body + "```\n\n\n",
            "prose before the first block": "Sure, here is the change:\n\n" + body,
            "prose between two blocks": body
            + "\nNext, the second edit:\n\n"
            + edit_block("src/b.py", "x", "y"),
            "wrapped in a diff fence": "```diff\n" + body + "```\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                blocks = qwen_edits.parse_edit_blocks(text)
                self.assertEqual(blocks[0], qwen_edits.EditBlock("src/a.py", ("old",), ("new",)))

    def test_indented_divider_in_a_truncated_search_is_not_a_divider(self) -> None:
        # SEARCH was meant to be "Title / <indented underline> / old ..." but
        # the response lost its real divider. The indented line must never be
        # promoted to the separator (that turned Title into old).
        cases = {
            "closer present": "FILE: docs/x.rst\n<<<<<<< SEARCH\nTitle\n  =======\nold\n>>>>>>> REPLACE\n",
            "cut off in search": "FILE: docs/x.rst\n<<<<<<< SEARCH\nTitle\n  =======\nold\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(
                    _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
                )
                self.assertEqual(
                    _outcome(qwen_edits.edits_to_diff, text, {"docs/x.rst": "Title\nexisting\n"}),
                    qwen_edits.EDIT_MALFORMED_OUTCOME,
                )

    def test_indented_markers_inside_a_block_are_body_content(self) -> None:
        text = (
            "FILE: docs/x.rst\n<<<<<<< SEARCH\nTitle\n  =======\nold\n=======\n"
            "Title\n  =======\nnew\n  >>>>>>> REPLACE\n>>>>>>> REPLACE\n"
        )

        [block] = qwen_edits.parse_edit_blocks(text)

        self.assertEqual(block.search, ("Title", "  =======", "old"))
        self.assertEqual(block.replace, ("Title", "  =======", "new", "  >>>>>>> REPLACE"))
        self.assertEqual(
            qwen_edits.apply_edit_blocks([block], {"docs/x.rst": "Title\n  =======\nold\nrest\n"}),
            {"docs/x.rst": "Title\n  =======\nnew\n  >>>>>>> REPLACE\nrest\n"},
        )

    def test_an_indented_file_line_does_not_retarget_the_next_block(self) -> None:
        text = (
            "FILE: src/a.py\n<<<<<<< SEARCH\nx\n=======\nX\n>>>>>>> REPLACE\n\n"
            "  FILE: src/b.py\n<<<<<<< SEARCH\nx2\n=======\nX2\n>>>>>>> REPLACE\n"
        )

        blocks = qwen_edits.parse_edit_blocks(text)

        self.assertEqual([b.path for b in blocks], ["src/a.py", "src/a.py"])
        self.assertEqual(
            _outcome(qwen_edits.edits_to_diff, text, {"src/a.py": "x\n", "src/b.py": "x2\n"}),
            qwen_edits.EDIT_NOT_FOUND_OUTCOME,
        )

    def test_a_column_0_file_line_still_switches_files(self) -> None:
        text = (
            "FILE: src/a.py\n<<<<<<< SEARCH\nx\n=======\nX\n>>>>>>> REPLACE\n\n"
            "FILE: src/b.py  \n<<<<<<< SEARCH\nx2\n=======\nX2\n>>>>>>> REPLACE\n"
        )

        self.assertEqual(
            [b.path.strip() for b in qwen_edits.parse_edit_blocks(text)], ["src/a.py", "src/b.py"]
        )

    def test_an_indented_block_is_not_a_block(self) -> None:
        text = "FILE: a.py\n  <<<<<<< SEARCH\n  x\n  =======\n  y\n  >>>>>>> REPLACE\n"

        self.assertEqual(_outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.NO_EDITS_OUTCOME)

    def test_markers_with_trailing_whitespace_still_parse(self) -> None:
        text = "FILE: src/a.py\n<<<<<<< SEARCH  \nold\n=======\r\nnew\n>>>>>>> REPLACE\t\n"

        [block] = qwen_edits.parse_edit_blocks(text)

        self.assertEqual(block, qwen_edits.EditBlock("src/a.py", ("old",), ("new",)))

    def test_empty_search_parses_as_an_empty_tuple(self) -> None:
        [block] = qwen_edits.parse_edit_blocks(
            "FILE: src/a.py\n<<<<<<< SEARCH\n=======\nnew\n>>>>>>> REPLACE\n"
        )

        self.assertEqual(block.search, ())

    def test_block_before_any_file_line_has_an_empty_path(self) -> None:
        [block] = qwen_edits.parse_edit_blocks("<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE")

        self.assertEqual(block.path, "")

    def test_no_blocks_is_no_edits_found(self) -> None:
        for text in (
            "",
            "sorry, I cannot help with that",
            "FILE: src/a.py\n",
            "```diff\n--- a/x\n+++ b/x\n```",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.NO_EDITS_OUTCOME
                )

    def test_incomplete_or_disordered_markers_are_malformed(self) -> None:
        cases = {
            "truncated in replace": "FILE: a\n<<<<<<< SEARCH\nx\n=======\ny",
            "truncated in search": "FILE: a\n<<<<<<< SEARCH\nx",
            "replace before divider": "FILE: a\n<<<<<<< SEARCH\nx\n>>>>>>> REPLACE\n",
            "second search inside replace": "FILE: a\n<<<<<<< SEARCH\nx\n=======\ny\n<<<<<<< SEARCH\n",
            "stray replace marker": edit_block("a", "x", "y") + ">>>>>>> REPLACE\n",
            "stray divider": "=======\n" + edit_block("a", "x", "y"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(
                    _outcome(qwen_edits.parse_edit_blocks, text), qwen_edits.EDIT_MALFORMED_OUTCOME
                )


if __name__ == "__main__":
    unittest.main()
