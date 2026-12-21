"""Drift guard for ``.github/instructions/*.instructions.md``.

Each scoped Copilot file is a hand-condensed view of ``concerns/`` guides and
repeats the path scope from ``concerns/selection.yaml``. These tests keep the
copy honest: size within Copilot's review read window, a usable ``applyTo``,
cited guides that exist, and guides that ``selection.yaml`` really selects for
a path the file claims to cover.
"""

from __future__ import annotations

import fnmatch
import re
import unittest
from pathlib import Path

from workflow.concern_select import all_concern_guides, select_guides

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIR = _REPO_ROOT / ".github" / "instructions"

# Copilot code review reads only the first 4000 characters of an instruction file.
_MAX_CHARS = 4000

# file -> (sample path the applyTo must cover, task types adding guides by role)
_SAMPLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "python.instructions.md": ("src/mail/sub/cli.py", ("review-fix",)),
    "tests.instructions.md": ("tests/mail_tests/test_x.py", ()),
    "workflows.instructions.md": ("workflows/code/x.yaml", ()),
    "llm-context.instructions.md": (".llm/FLOWS.yaml", ()),
    "docs.instructions.md": ("docs/guide.md", ()),
    "slides.instructions.md": ("src/slides/build.py", ()),
    "phone.instructions.md": ("src/phone/layout.py", ()),
    "resume-copy.instructions.md": ("src/resume/examples/p.yaml", ()),
}

_FRONTMATTER = re.compile(r"\A---\napplyTo: \"([^\"]+)\"\n(?:[a-zA-Z]+: .*\n)*---\n")
_SOURCE_LINE = re.compile(r"^Source of truth: (.+)$", re.M)


def _cited_guides(text: str) -> set[str]:
    """Guide filenames from the 'Source of truth:' line, expanding {a,b}.md."""
    match = _SOURCE_LINE.search(text)
    if match is None:
        raise ValueError("missing 'Source of truth:' line")
    names: set[str] = set()
    line = match.group(1)
    for braces in re.findall(r"\{([^}]+)\}\.md", line):
        names.update(f"{n.strip()}.md" for n in braces.split(","))
    line = re.sub(r"\{[^}]+\}\.md", "", line)
    names.update(re.findall(r"concerns/([a-z-]+\.md)", line))
    return names


def _matches(path: str, pattern: str) -> bool:
    # fnmatch's "*" crosses "/", so "src/**/*.py" covers nested paths; a
    # "**/" prefix also has to match zero directories.
    candidates = {pattern, pattern.replace("**/", "")}
    return any(fnmatch.fnmatch(path, c) for c in candidates)


class TestScopedCopilotInstructions(unittest.TestCase):
    def test_every_file_has_a_sample_and_every_sample_exists(self) -> None:
        on_disk = {p.name for p in _DIR.glob("*.instructions.md")}
        self.assertEqual(on_disk, set(_SAMPLES))

    def test_files_fit_the_review_read_window(self) -> None:
        main = _REPO_ROOT / ".github" / "copilot-instructions.md"
        for path in [main, *_DIR.glob("*.instructions.md")]:
            with self.subTest(file=path.name):
                self.assertLessEqual(len(path.read_text(encoding="utf-8")), _MAX_CHARS)

    def test_apply_to_covers_the_sample_path(self) -> None:
        for name, (sample, _) in _SAMPLES.items():
            with self.subTest(file=name):
                text = (_DIR / name).read_text(encoding="utf-8")
                front = _FRONTMATTER.match(text)
                if front is None:
                    self.fail("frontmatter must be applyTo only")
                patterns = front.group(1).split(",")
                self.assertTrue(
                    any(_matches(sample, p.strip()) for p in patterns),
                    f"{sample} not covered by {patterns}",
                )

    def test_cited_guides_exist_and_are_selected_for_the_scope(self) -> None:
        existing = set(all_concern_guides())
        for name, (sample, task_types) in _SAMPLES.items():
            with self.subTest(file=name):
                cited = _cited_guides((_DIR / name).read_text(encoding="utf-8"))
                self.assertTrue(cited, "no guides cited")
                self.assertLessEqual(cited, existing)
                selected = set(select_guides([sample]))
                for task in task_types:
                    selected |= set(select_guides(task_type=task))
                self.assertLessEqual(cited, selected, "cites guides selection.yaml does not select")


if __name__ == "__main__":
    unittest.main()
