"""Drift guard for ``.github/instructions/*.instructions.md``.

Each scoped Copilot file is a hand-condensed view of ``concerns/`` guides and
repeats the path scope from ``concerns/selection.yaml``. These tests keep the
copy honest: size within Copilot's review read window, an ``applyTo``-only
frontmatter, cited guides that exist, and boundary paths that both match the
declared scope and are selected onto the cited guides by ``selection.yaml``.
"""

from __future__ import annotations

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
            "workflows/a/b/c.yml",
            "skills/SKILL.md",
            "SKILL.md",
        ),
        (),
    ),
    "llm-context.instructions.md": (
        (
            ".llm/FLOWS.yaml",
            ".llm/CONTEXT.md",
            ".llm/a/b.md",
            ".claude/agents/x.md",
            ".claude/agents/a/x.md",
        ),
        (),
    ),
    "docs.instructions.md": (("README.md", "docs/guide.md", "README", "docs/README"), ()),
    "slides.instructions.md": (
        ("src/slides/build.py", "src/slides/a/b.py", "deck.pptx", "decks/a.pptx"),
        (),
    ),
    "phone.instructions.md": (
        (
            "src/phone/layout.py",
            "src/phone/a/b.py",
            "out/ios.iconlayout.json",
            "ios.iconlayout.json",
            "out/ios.iconmap.current.json",
        ),
        (),
    ),
    "resume-copy.instructions.md": (
        (
            "src/resume/config/p.yaml",
            "src/resume/config/a/p.yaml",
            "src/resume/examples/p.yaml",
            "src/resume/examples/a/p.yaml",
            "profiles/linkedin.yaml",
            "linkedin.yaml",
            "linkedin_export.yml",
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
# A bare or ``concerns/``-prefixed lowercase name. The lookbehinds stop it
# matching the tail of ``Claude.md`` or a path such as ``docs/x.md``.
_LEFTOVER_GUIDE = re.compile(r"(?:(?<![\w/.-])|(?<=concerns/))[a-z0-9_.-]+\.md\b")


def _cited_guides(text: str) -> set[str]:
    """Guide filenames on the 'Source of truth:' line.

    Handles ``concerns/x.md``, bare ```x.md``` and the ``concerns/{a,b}.md`` form.
    Raises ``ValueError`` on a bare or ``concerns/``-prefixed lowercase ``*.md``
    name it cannot parse, so a citation is never dropped silently.
    """
    match = _SOURCE_LINE.search(text)
    if match is None:
        raise ValueError("missing 'Source of truth:' line")
    line = match.group(1)
    names: set[str] = set()
    for braces in _BRACE_CITATION.findall(line):
        names.update(f"{n.strip()}.md" for n in braces.split(","))
    rest = _BRACE_CITATION.sub("", line)
    names.update(_BARE_CITATION.findall(rest))
    # A guide-shaped name the patterns above skipped would otherwise vanish.
    leftover = _LEFTOVER_GUIDE.findall(_BARE_CITATION.sub("", rest))
    if leftover:
        raise ValueError(f"unparsed guide citation(s): {leftover}")
    return names


def _apply_to(name: str) -> list[str]:
    text = (_DIR / name).read_text(encoding="utf-8")
    front = _FRONTMATTER.match(text)
    if front is None:
        raise ValueError(f"{name}: frontmatter must be exactly applyTo")
    return [p.strip() for p in front.group(1).split(",")]


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """GitHub-style glob: ``*`` stays inside a segment, ``**/`` spans zero or more.

    ``fnmatch`` lets ``*`` cross ``/``, so a pattern such as ``src/phone/*``
    would pass here while Copilot skips every nested file. ``**`` is recursive
    only as a whole path segment; elsewhere (``src/**.py``) it acts like ``*``.
    ``[...]`` and ``{a,b}`` are deliberately literal: a pattern using them
    matches nothing and fails the sample-coverage test loudly.
    """
    out: list[str] = []
    i = 0
    while i < len(pattern):
        segment_start = i == 0 or pattern[i - 1] == "/"
        if segment_start and pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif segment_start and pattern.startswith("**", i) and i + 2 == len(pattern):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def _matches(path: str, pattern: str) -> bool:
    return _glob_regex(pattern).fullmatch(path) is not None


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

    def test_every_recursive_pattern_has_a_sample_that_needs_the_recursion(self) -> None:
        # Narrowing "**" to "*" must fail: some sample has to match the pattern
        # but not its single-level form, or the narrowing goes unnoticed.
        for name, (samples, _) in _SAMPLES.items():
            for pattern in _apply_to(name):
                if "**" not in pattern:
                    continue
                narrowed = pattern.replace("**", "*")
                with self.subTest(file=name, pattern=pattern):
                    self.assertTrue(
                        any(_matches(s, pattern) and not _matches(s, narrowed) for s in samples),
                        f"no sample needs the recursion in {pattern}",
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


class TestGlobMatcher(unittest.TestCase):
    def test_single_star_does_not_cross_a_slash(self) -> None:
        self.assertFalse(_matches("src/phone/a/b.py", "src/phone/*"))
        self.assertTrue(_matches("src/phone/a.py", "src/phone/*"))

    def test_double_star_prefix_matches_zero_directories(self) -> None:
        self.assertTrue(_matches("test_x.py", "**/test_*.py"))
        self.assertTrue(_matches("a/b/test_x.py", "**/test_*.py"))

    def test_double_star_suffix_spans_nested_paths(self) -> None:
        self.assertTrue(_matches("src/phone/a/b.py", "src/phone/**"))

    def test_double_star_inside_a_segment_acts_like_single_star(self) -> None:
        self.assertFalse(_matches("src/a/b.py", "src/**.py"))
        self.assertTrue(_matches("src/b.py", "src/**.py"))

    def test_literal_dot_is_not_a_wildcard(self) -> None:
        self.assertFalse(_matches("xyaml", "x.yaml"))


class TestCitationParsing(unittest.TestCase):
    def test_unparsed_guide_name_is_rejected(self) -> None:
        for line in (
            "Source of truth: concerns/phone-layout.md.",
            "Source of truth: `concerns/phone_layout.md`.",
            "Source of truth: `concerns/tests.md` and concerns/phone.layout.md.",
        ):
            with self.subTest(line=line):
                with self.assertRaises(ValueError):
                    _cited_guides(line)

    def test_repo_file_mentions_are_not_citations(self) -> None:
        for mention in (
            "CLAUDE.md",
            "Claude.md",
            "docs/workflow-engine.md",
            ".github/copilot-instructions.md",
        ):
            with self.subTest(mention=mention):
                text = f"Source of truth: `concerns/a.md`. Rules from {mention}."
                self.assertEqual(_cited_guides(text), {"a.md"})


if __name__ == "__main__":
    unittest.main()
