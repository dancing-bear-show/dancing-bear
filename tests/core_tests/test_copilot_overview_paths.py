"""Copilot ccr-overview-v2 parser: repo path safety, protected paths, and the check-paths CLI."""

from __future__ import annotations

import argparse
import unittest

from core.copilot_overview import parse_overview
from core.overview_paths import (
    ESCAPES_REPO,
    PROTECTED_PATH,
    classify_repo_path,
    safe_repo_path,
)
from tests.core_tests.copilot_overview_helpers import ZWSP, _body, _review, _section, _unlinked


class TestPathSafety(unittest.TestCase):
    """Unlinked paths come from review-body HTML and reach an editing agent."""

    def test_repo_relative_paths_are_accepted(self):
        for raw, expected in (
            ("src/foo.py", "src/foo.py"),
            ("./src/foo.py", "src/foo.py"),
            ("src//foo.py", "src/foo.py"),
            (f"src/{ZWSP}foo.py", "src/foo.py"),
            ("docs/.github-notes.md", "docs/.github-notes.md"),
            ("src/claude/x.py", "src/claude/x.py"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(safe_repo_path(raw), expected)

    def test_escaping_paths_are_rejected(self):
        for raw in (
            "../../../.github/workflows/ci.yml",
            "src/../../etc/passwd",
            "/etc/passwd",
            "~/.ssh/id_rsa",
            "C:/Windows/win.ini",
            "src\\..\\secret",
            "..",
            ".",
            "",
            "src/foo\x00.py",
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(safe_repo_path(raw))

    def test_traversal_path_is_reported_but_never_dispatchable(self):
        review = _review(
            _body(
                _section(
                    "Previously missed",
                    1,
                    _unlinked("Crafted", "../../../.github/workflows/ci.yml", 1),
                )
            )
        )

        out = parse_overview([review], [])

        (entry,) = out["findings"].values()
        self.assertIsNone(entry["path"])
        self.assertEqual(entry["path_rejected"], "../../../.github/workflows/ci.yml")
        self.assertFalse(entry["resolvable"])
        self.assertEqual(entry["title"], "Crafted")

    def test_cited_path_is_normalised_into_path_and_id(self):
        """`./src//foo.py` and `src/foo.py` are one file and must be one id,
        or a single finding splits in two across reviews."""
        review = _review(
            _body(_section("Previously missed", 1, _unlinked("Fine", "./src//foo.py", 3)))
        )

        out = parse_overview([review], [])

        self.assertEqual(list(out["findings"]), ["unlinked:src/foo.py:3"])
        self.assertEqual(out["findings"]["unlinked:src/foo.py:3"]["path"], "src/foo.py")

    def test_safe_path_leaves_path_rejected_null(self):
        review = _review(
            _body(_section("Previously missed", 1, _unlinked("Fine", "src/foo.py", 3)))
        )

        (entry,) = parse_overview([review], [])["findings"].values()

        self.assertEqual(entry["path"], "src/foo.py")
        self.assertIsNone(entry["path_rejected"])


class TestProtectedPaths(unittest.TestCase):
    """In-repo infrastructure a fixer must never edit — its edits are pushed
    before verification runs."""

    def test_protected_paths_are_classified(self):
        for raw, normalised in (
            (".git/hooks/pre-commit", ".git/hooks/pre-commit"),
            (".git/config", ".git/config"),
            (".GIT/hooks/pre-commit", ".GIT/hooks/pre-commit"),
            ("vendor/lib/.git/config", "vendor/lib/.git/config"),
            (".github/workflows/ci.yml", ".github/workflows/ci.yml"),
            (".claude/settings.json", ".claude/settings.json"),
            (".Claude/hooks/x.sh", ".Claude/hooks/x.sh"),
            (".envrc", ".envrc"),
            ("sub/dir/.envrc", "sub/dir/.envrc"),
            ("./.git/config", ".git/config"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(classify_repo_path(raw), (normalised, PROTECTED_PATH))
                self.assertIsNone(safe_repo_path(raw))

    def test_escaping_paths_are_classified_apart_from_protected_ones(self):
        self.assertEqual(classify_repo_path("../x"), (None, ESCAPES_REPO))
        self.assertEqual(classify_repo_path("/etc/passwd"), (None, ESCAPES_REPO))

    def test_lookalike_names_are_not_protected(self):
        """Only whole segments match: `.github` at the top, not `.github-x`."""
        for raw in (
            "docs/.github-notes.md",
            "src/git/x.py",
            "notes/.envrc.md",
            "src/.claude_helper.py",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(classify_repo_path(raw), (raw, None))

    def test_protected_finding_is_reported_with_a_stable_id(self):
        review = _review(
            _body(
                _section(
                    "Previously missed",
                    1,
                    _unlinked("Hook edge case", ".claude/hooks/guard.sh", 12),
                )
            )
        )

        out = parse_overview([review], [])

        entry = out["findings"]["unlinked:.claude/hooks/guard.sh:12"]
        self.assertIsNone(entry["path"])
        self.assertEqual(entry["path_rejected"], ".claude/hooks/guard.sh")
        self.assertEqual(entry["path_rejected_reason"], PROTECTED_PATH)
        self.assertEqual(entry["line"], 12)

    def test_escaping_finding_records_its_reason(self):
        review = _review(_body(_section("Previously missed", 1, _unlinked("Bad", "../../x.py", 1))))

        (entry,) = parse_overview([review], [])["findings"].values()

        self.assertEqual(entry["path_rejected_reason"], ESCAPES_REPO)


class TestCheckPathsCli(unittest.TestCase):
    """The backstop commit-and-push runs before staging anything."""

    def _run(self, *paths):
        import contextlib
        import io

        from workflow.cli_dispatch_gate import _cmd_check_paths

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = _cmd_check_paths(argparse.Namespace(paths=list(paths)))
        return code, out.getvalue()

    def test_safe_paths_pass(self):
        code, printed = self._run("src/core/x.py", "tests/core_tests/test_x.py")

        self.assertEqual(code, 0)
        self.assertEqual(printed, "")

    def test_any_refused_path_fails_the_whole_check(self):
        code, printed = self._run("src/ok.py", ".git/hooks/pre-commit", "../escape.py")

        self.assertNotEqual(code, 0)
        self.assertIn("REFUSED protected-path: .git/hooks/pre-commit", printed)
        self.assertIn("REFUSED escapes-repo: ../escape.py", printed)
        self.assertNotIn("src/ok.py", printed)
