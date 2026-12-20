"""The fill-drafter agent's frontmatter must keep Bash and Edit withheld.

Stage-level ``tools:``/``access:`` in a workflow are lint-only, so the agent
frontmatter is one of the only runtime gates (the other is the
``fill-drafter-guard.sh`` PreToolUse hook, covered by its own shell suite).
"""

from __future__ import annotations

import unittest

from tests.fixtures import repo_root

AGENT = repo_root() / ".claude" / "agents" / "fill-drafter.md"
WORKFLOW = repo_root() / "workflows" / "forms" / "prep-fill.yaml"

ALLOWED = {"Read", "Write", "Grep", "Glob"}
WITHHELD = {"Bash", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Agent"}


def _frontmatter() -> dict[str, str]:
    lines = AGENT.read_text(encoding="utf-8").splitlines()
    if lines[0] != "---":
        raise AssertionError("agent file must start with frontmatter")
    out: dict[str, str] = {}
    for line in lines[1:]:
        if line == "---":
            return out
        if line.startswith((" ", "#", "-")) or ":" not in line:
            continue
        key, _, value = line.partition(":")
        out[key.strip()] = value.strip()
    raise AssertionError("unterminated frontmatter")


def _csv(value: str) -> set[str]:
    return {t.strip() for t in value.split(",") if t.strip()}


class FillDrafterFrontmatterTests(unittest.TestCase):
    def test_tools_allowlist_is_exactly_read_write_grep_glob(self) -> None:
        fm = _frontmatter()
        self.assertIn("tools", fm, "no tools allowlist: the agent would inherit every tool")
        self.assertEqual(_csv(fm["tools"]), ALLOWED)

    def test_bash_and_edit_are_not_granted(self) -> None:
        granted = _csv(_frontmatter().get("tools", ""))
        self.assertEqual(sorted(granted & WITHHELD), [])

    def test_disallowed_tools_names_the_withheld_set(self) -> None:
        fm = _frontmatter()
        self.assertLessEqual(WITHHELD, _csv(fm.get("disallowedTools", "")))
        self.assertNotIn("Write", _csv(fm["disallowedTools"]))

    def test_prep_fill_draft_stage_uses_fill_drafter(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        stage = text.split("- name: draft-fill", 1)[1].split("- name: validate-draft", 1)[0]
        self.assertIn("role: fill-drafter", stage)
        self.assertNotIn("role: doc-writer", stage)


if __name__ == "__main__":
    unittest.main()
