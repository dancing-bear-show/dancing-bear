"""Tests for workflow include: nested includes and circular detection.

Covers:
- Circular include detection
- Nested include expansion and parsing
- Include entry extraction
- Error cases for nested fragments
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import cast

from workflow.parser import WorkflowParseError

# ---------------------------------------------------------------------------
# _expand_includes: circular include detection (line 281)
# ---------------------------------------------------------------------------


class TestExpandIncludesCircularDetection(unittest.TestCase):
    def test_circular_include_raises(self) -> None:
        """Line 281: circular include detected when visited set contains fragment path."""
        from workflow.include import FragmentContext, _expand_includes
        from workflow.models import IncludeSpec

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            frag_a = tmp_path / "frag_a.yaml"
            frag_a.write_text(
                textwrap.dedent("""\
                fragment: true
                stages:
                  - name: step-a
                    kind: gather
                    description: Step A
                    agent:
                      role: researcher
            """)
            )
            inc = IncludeSpec(path=str(frag_a), prefix="a", depends_on=(), reads_from=(), params={})
            ctx = FragmentContext(source="<test>", source_path=tmp_path / "workflow.yaml")
            # Pre-seed visited with frag_a's resolved key to trigger circular detection
            already_visited = frozenset([str(frag_a.resolve())])

            with self.assertRaisesRegex(WorkflowParseError, "circular include"):
                _expand_includes((), (inc,), ctx, _visited=already_visited)


# ---------------------------------------------------------------------------
# _expand_includes: nested includes (line 291)
# ---------------------------------------------------------------------------


class TestExpandIncludesNested(unittest.TestCase):
    def test_nested_include_expanded(self) -> None:
        """Line 291: frag_raw_includes is non-empty -> recursive _expand_includes."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)

            inner_frag = tmp_path / "inner.yaml"
            inner_frag.write_text(
                textwrap.dedent("""\
                fragment: true
                stages:
                  - name: inner-step
                    kind: gather
                    description: Inner step
                    agent:
                      role: researcher
            """)
            )

            outer_frag = tmp_path / "outer.yaml"
            outer_frag.write_text(
                textwrap.dedent(f"""\
                fragment: true
                include:
                  - path: {inner_frag}
                    prefix: inner
                stages:
                  - name: outer-step
                    kind: gather
                    description: Outer step
                    agent:
                      role: researcher
            """)
            )

            workflow_yaml = textwrap.dedent(f"""\
                name: test-nested
                version: "1.0"
                description: Test nested includes
                trigger:
                  source: manual
                stages:
                  - name: root-step
                    kind: gather
                    description: Root step
                    agent:
                      role: researcher
                include:
                  - path: {outer_frag}
                    prefix: outer
                    depends_on: [root-step]
            """)
            from workflow.parser import parse_workflow_str

            wf = parse_workflow_str(workflow_yaml, source="<test>")
            names = [s.name for s in wf.stages]
            self.assertIn("root-step", names)
            self.assertTrue(any("outer" in n for n in names))
            self.assertTrue(any("inner" in n for n in names))


# ---------------------------------------------------------------------------
# _parse_nested_includes: error branches (lines 308-309, 312, 317-325)
# ---------------------------------------------------------------------------


class TestParseNestedIncludes(unittest.TestCase):
    def test_invalid_yaml_returns_empty(self) -> None:
        """Lines 308-309: YAML parse error -> return ()."""
        from workflow.include import _parse_nested_includes

        result = _parse_nested_includes(":\n  - [unclosed", source="test.yaml")
        self.assertEqual(result, ())

    def test_non_dict_top_level_returns_empty(self) -> None:
        """Line 312: not a dict -> return ()."""
        from workflow.include import _parse_nested_includes

        result = _parse_nested_includes("- item1\n- item2\n", source="test.yaml")
        self.assertEqual(result, ())

    def test_no_include_key_returns_empty(self) -> None:
        """Line 315-316: include key absent -> return ()."""
        from workflow.include import _parse_nested_includes

        result = _parse_nested_includes("fragment: true\nstages: []\n", source="test.yaml")
        self.assertEqual(result, ())

    def test_include_not_a_list_raises(self) -> None:
        """Lines 317-320: include is not a list -> raise WorkflowParseError."""
        from workflow.include import _parse_nested_includes

        content = "fragment: true\ninclude: not-a-list\nstages: []\n"
        with self.assertRaisesRegex(WorkflowParseError, "'include' must be a list"):
            _parse_nested_includes(content, source="test.yaml")

    def test_empty_include_list_returns_empty(self) -> None:
        """Lines 322-323: include is empty list -> return ()."""
        from workflow.include import _parse_nested_includes

        content = "fragment: true\ninclude: []\nstages: []\n"
        result = _parse_nested_includes(content, source="test.yaml")
        self.assertEqual(result, ())

    def test_valid_include_list_returns_specs(self) -> None:
        """Line 325: valid include entries -> tuple of IncludeSpec."""
        from workflow.include import _parse_nested_includes
        from workflow.models import IncludeSpec

        content = textwrap.dedent("""\
            fragment: true
            include:
              - path: shared/helper.yaml
                prefix: h
            stages: []
        """)
        result = _parse_nested_includes(content, source="test.yaml")
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], IncludeSpec)
        self.assertEqual(result[0].path, "shared/helper.yaml")


# ---------------------------------------------------------------------------
# extract_include_entries: YAML error and non-dict cases
# ---------------------------------------------------------------------------


class TestExtractIncludeEntries(unittest.TestCase):
    def test_invalid_yaml_returns_empty(self) -> None:
        from workflow.include import extract_include_entries

        result = extract_include_entries(":\n  - [unclosed")
        self.assertEqual(result, [])

    def test_non_dict_returns_empty(self) -> None:
        from workflow.include import extract_include_entries

        result = extract_include_entries("- item1\n- item2\n")
        self.assertEqual(result, [])

    def test_include_not_a_list_returns_empty(self) -> None:
        from workflow.include import extract_include_entries

        result = extract_include_entries("include: not-a-list\n")
        self.assertEqual(result, [])

    def test_valid_include_list_returned(self) -> None:
        from workflow.include import extract_include_entries

        content = "include:\n  - path: shared/frag.yaml\n"
        result = extract_include_entries(content)
        self.assertEqual(len(result), 1)
        entry = cast(dict[str, object], result[0])
        self.assertEqual(entry["path"], "shared/frag.yaml")


if __name__ == "__main__":
    unittest.main()
