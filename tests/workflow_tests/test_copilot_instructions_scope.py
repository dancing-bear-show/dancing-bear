"""Drift guard for ``.github/instructions/*.instructions.md``.

Each scoped Copilot file is a hand-condensed view of ``concerns/`` guides and
repeats the path scope from ``concerns/selection.yaml``. These tests keep the
copy honest: size within Copilot's review read window, an ``applyTo``-only
frontmatter, cited guides that exist, and boundary paths that both match the
declared scope and are selected onto the cited guides by ``selection.yaml``.
"""

from __future__ import annotations

import fnmatch
import re
import unittest
from pathlib import Path

from workflow.concern_select import all_concern_guides, select_guides


def _find_repo_root() -> Path:
    """Nearest ancestor holding pyproject.toml, so moving this file is safe."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise RuntimeError(f"no pyproject.toml above {here}")


_REPO_ROOT = _find_repo_root()
_DIR = _REPO_ROOT / ".github" / "instructions"

# Copilot code review reads only the first 4000 characters of an instruction file.
_MAX_CHARS = 4000

# file -> (boundary paths applyTo must cover, task types adding guides by role).
# Every applyTo pattern needs a sample here, including zero-directory forms
# ("README", "SKILL.md") and each top-level root a pattern names.
_SAMPLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "python.instructions.md": (
        (
            "src/mail/sub/cli.py",
            "src/x.py",
            "bin/x.py",
            ".claude/hooks/x.py",
            "configs/llm/x.py",
            "tests/mail_tests/test_x.py",
            "scripts/x.py",
        ),
        ("review-fix",),
    ),
    "tests.instructions.md": (
        ("tests/mail_tests/test_x.py", "tests/test_x.py", "pkg/test_x.py", "test_x.py"),
        (),
    ),
    "workflows.instructions.md": (
        (
            "workflows/x.yaml",
            "workflows/a/x.yaml",
            "workflows/a/b.yml",
            "skills/SKILL.md",
            "SKILL.md",
        ),
        (),
    ),
    "llm-context.instructions.md": (
        (".llm/FLOWS.yaml", ".llm/CONTEXT.md", ".claude/agents/x.md"),
        (),
    ),
    "docs.instructions.md": (("README.md", "docs/guide.md", "README", "docs/README"), ()),
    "slides.instructions.md": (("src/slides/build.py", "deck.pptx", "decks/a.pptx"), ()),
    "phone.instructions.md": (
        (
            "src/phone/layout.py",
            "out/ios.iconlayout.json",
            "ios.iconlayout.json",
            "out/ios.iconmap.current.json",
        ),
        (),
    ),
    "resume-copy.instructions.md": (
        (
            "src/resume/config/p.yaml",
            "src/resume/examples/p.yaml",
            "profiles/linkedin.yaml",
            "linkedin.yaml",
            "a/linkedin_export.yml",
        ),
        (),
    ),
}

# applyTo and nothing else: an unsupported key would otherwise pass this guard.
_FRONTMATTER = re.compile(r"\A---\napplyTo: \"([^\"]+)\"\n---\n")
_SOURCE_LINE = re.compile(r"^Source of truth: (.+)$", re.M)
_BRACE_CITATION = re.compile(r"\{([^}]+)\}\.md")
_BARE_CITATION = re.compile(r"`(?:concerns/)?([a-z][a-z-]*\.md)`")


def _cited_guides(text: str) -> set[str]:
    """Guide filenames on the 'Source of truth:' line.

    Handles ``concerns/x.md``, bare ```x.md``` and the ``concerns/{a,b}.md`` form.
    """
    match = _SOURCE_LINE.search(text)
    if match is None:
        raise ValueError("missing 'Source of truth:' line")
    line = match.group(1)
    names: set[str] = set()
    for braces in _BRACE_CITATION.findall(line):
        names.update(f"{n.strip()}.md" for n in braces.split(","))
    names.update(_BARE_CITATION.findall(_BRACE_CITATION.sub("", line)))
    return names


def _apply_to(name: str) -> list[str]:
    text = (_DIR / name).read_text(encoding="utf-8")
    front = _FRONTMATTER.match(text)
    if front is None:
        raise ValueError(f"{name}: frontmatter must be exactly applyTo")
    return [p.strip() for p in front.group(1).split(",")]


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

    def test_frontmatter_is_apply_to_only(self) -> None:
        for name in _SAMPLES:
            with self.subTest(file=name):
                self.assertTrue(_apply_to(name))

    def test_frontmatter_with_an_extra_key_is_rejected(self) -> None:
        text = '---\napplyTo: "src/**"\nexcludeAgent: "x"\n---\nbody\n'
        self.assertIsNone(_FRONTMATTER.match(text))

    def test_apply_to_covers_every_boundary_path(self) -> None:
        for name, (samples, _) in _SAMPLES.items():
            patterns = _apply_to(name)
            for sample in samples:
                with self.subTest(file=name, path=sample):
                    self.assertTrue(
                        any(_matches(sample, p) for p in patterns),
                        f"{sample} not covered by {patterns}",
                    )

    def test_every_pattern_is_exercised_by_a_sample(self) -> None:
        for name, (samples, _) in _SAMPLES.items():
            for pattern in _apply_to(name):
                with self.subTest(file=name, pattern=pattern):
                    self.assertTrue(
                        any(_matches(s, pattern) for s in samples),
                        f"no sample exercises {pattern}",
                    )

    def test_cited_guides_exist(self) -> None:
        existing = set(all_concern_guides())
        for name in _SAMPLES:
            with self.subTest(file=name):
                cited = _cited_guides((_DIR / name).read_text(encoding="utf-8"))
                self.assertTrue(cited, "no guides cited")
                self.assertLessEqual(cited, existing)

    def test_selection_yaml_selects_the_cited_guides_for_the_scope(self) -> None:
        for name, (samples, task_types) in _SAMPLES.items():
            with self.subTest(file=name):
                cited = _cited_guides((_DIR / name).read_text(encoding="utf-8"))
                selected: set[str] = set()
                for sample in samples:
                    chosen = set(select_guides([sample]))
                    self.assertTrue(chosen & cited, f"{sample} selects none of {sorted(cited)}")
                    selected |= chosen
                for task in task_types:
                    selected |= set(select_guides(task_type=task))
                self.assertLessEqual(cited, selected, "cites guides selection.yaml does not select")

    def test_bare_and_brace_citations_are_both_parsed(self) -> None:
        text = (
            "Source of truth: `concerns/tests.md` (+ `correctness.md`) and `concerns/{a,b}.md`.\n"
        )
        self.assertEqual(_cited_guides(text), {"tests.md", "correctness.md", "a.md", "b.md"})


if __name__ == "__main__":
    unittest.main()
