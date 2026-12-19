"""Covers the reference, stale-superseded-PR, and current on-disk format checks."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from memory.validation import run_checks
from tests.memory_tests.fixtures import CURRENT_FORMAT_INDEX, CURRENT_FORMAT_MEMORY, MemoryTestCase
from tests.memory_tests.validation_helpers import _make_memory, _make_store

# ---------------------------------------------------------------------------
# stale-superseded-pr check
# ---------------------------------------------------------------------------

_PROJECT_CONTENT = (
    "---\n"
    "name: {name}\n"
    "description: {desc}\n"
    "metadata:\n"
    "  type: project\n"
    "  node_type: memory\n"
    "---\n\n"
    "**Why:** Testing.\n\n**How to apply:** {body}\n"
)


_FEEDBACK_CONTENT_VAL = (
    "---\n"
    "name: {name}\n"
    "description: {desc}\n"
    "metadata:\n"
    "  type: feedback\n"
    "  node_type: memory\n"
    "---\n\n"
    "**Why:** Testing.\n\n**How to apply:** {body}\n"
)


def _make_project_memory(tmp_path: Path, slug: str, body: str):
    from memory.parser import parse_memory_file

    f = tmp_path / f"{slug}.md"
    content = _PROJECT_CONTENT.format(name=slug, desc="desc", body=body)
    f.write_text(content, encoding="utf-8")
    return parse_memory_file(f, project_slug="test-slug")


class TestRefChecks(MemoryTestCase):
    def test_ref_broken_wikilink_detected(self) -> None:
        m = _make_memory(
            self.tmp,
            "ref_mem",
            "---\ntype: feedback\n---\n\nSee [[broken_wikilink_target]] for more.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-broken-wikilink",))
        broken = [r for r in results if r.check_id == "ref-broken-wikilink"]
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0].severity, "warn")

    def test_ref_known_wikilink_no_finding(self) -> None:
        m1 = _make_memory(
            self.tmp,
            "mem_one",
            "---\ntype: feedback\n---\n\nSee [[mem_two]] for more.\n",
        )
        m2 = _make_memory(
            self.tmp,
            "mem_two",
            "---\ntype: feedback\n---\n\nI exist.\n",
        )
        store = _make_store(self.tmp, memories=(m1, m2))
        results = run_checks(store, checks=("ref-broken-wikilink",))
        broken = [r for r in results if r.check_id == "ref-broken-wikilink"]
        self.assertEqual(broken, [])

    def test_ref_dead_path_skipped_without_repo(self) -> None:
        """ref-dead-path requires repo= kwarg; without it returns no results."""
        m = _make_memory(
            self.tmp,
            "path_mem",
            "---\ntype: feedback\n---\n\nSee src/core/nonexistent/file.py for details.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-dead-path",))
        dead_path = [r for r in results if r.check_id == "ref-dead-path"]
        self.assertEqual(dead_path, [])


# ---------------------------------------------------------------------------
# ref-dead-path with repo set
# ---------------------------------------------------------------------------


class TestRefDeadPath(MemoryTestCase):
    def test_dead_path_detected_with_repo(self) -> None:
        """A path mention pointing to a non-existent file under repo must fire."""
        repo_dir = self.tmp / "repo"
        repo_dir.mkdir()
        m = _make_memory(
            self.tmp,
            "dead_path_mem",
            "---\ntype: feedback\n---\n\nSee src/core/nonexistent/module.py for reference.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-dead-path",), repo=str(repo_dir))
        dead = [r for r in results if r.check_id == "ref-dead-path"]
        self.assertEqual(len(dead), 1)
        self.assertEqual(dead[0].severity, "warn")
        self.assertFalse(dead[0].fixable)
        self.assertIn("nonexistent", dead[0].message)

    def test_live_path_no_finding_with_repo(self) -> None:
        """A path mention pointing to a real file under repo must produce no finding."""
        repo_dir = self.tmp / "repo"
        live_file = repo_dir / "src" / "myapp" / "existing" / "module.py"
        live_file.parent.mkdir(parents=True)
        live_file.write_text("# exists\n", encoding="utf-8")

        m = _make_memory(
            self.tmp,
            "live_path_mem",
            "---\ntype: feedback\n---\n\nSee src/myapp/existing/module.py for reference.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-dead-path",), repo=str(repo_dir))
        dead = [r for r in results if r.check_id == "ref-dead-path"]
        self.assertEqual(dead, [])

    def test_dead_path_skipped_when_prefix_not_matched(self) -> None:
        """A path not matching the dead-path prefixes must not fire even with repo set."""
        repo_dir = self.tmp / "repo"
        repo_dir.mkdir()
        m = _make_memory(
            self.tmp,
            "other_path_mem",
            "---\ntype: feedback\n---\n\nSee some/other/path/file.py for context.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-dead-path",), repo=str(repo_dir))
        dead = [r for r in results if r.check_id == "ref-dead-path"]
        self.assertEqual(dead, [])


# ---------------------------------------------------------------------------
# ref-dead-cli with repo set
# ---------------------------------------------------------------------------


class TestRefDeadCli(MemoryTestCase):
    def test_dead_cli_detected_with_repo(self) -> None:
        """A ./bin/nonexistent reference with repo set must fire ref-dead-cli."""
        repo_dir = self.tmp / "repo"
        (repo_dir / "bin").mkdir(parents=True)
        m = _make_memory(
            self.tmp,
            "dead_cli_mem",
            "---\ntype: feedback\n---\n\nRun ./bin/nonexistent to start.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-dead-cli",), repo=str(repo_dir))
        dead = [r for r in results if r.check_id == "ref-dead-cli"]
        self.assertEqual(len(dead), 1)
        self.assertEqual(dead[0].severity, "warn")
        self.assertFalse(dead[0].fixable)
        self.assertIn("nonexistent", dead[0].message)

    def test_live_cli_no_finding_with_repo(self) -> None:
        """A ./bin/existing reference to a real binary must produce no finding."""
        repo_dir = self.tmp / "repo"
        bin_dir = repo_dir / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "existing-tool").write_text("#!/bin/sh\n", encoding="utf-8")

        m = _make_memory(
            self.tmp,
            "live_cli_mem",
            "---\ntype: feedback\n---\n\nRun ./bin/existing-tool to check status.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-dead-cli",), repo=str(repo_dir))
        dead = [r for r in results if r.check_id == "ref-dead-cli"]
        self.assertEqual(dead, [])

    def test_dead_cli_skipped_without_repo(self) -> None:
        """ref-dead-cli must return empty when no repo is set."""
        m = _make_memory(
            self.tmp,
            "cli_no_repo",
            "---\ntype: feedback\n---\n\nRun ./bin/nonexistent-cli to start.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("ref-dead-cli",))
        dead = [r for r in results if r.check_id == "ref-dead-cli"]
        self.assertEqual(dead, [])

    def test_dead_cli_fallback_succeeds_when_repo_garbled(self) -> None:
        """When ctx.repo has no bin/ dir, git fallback finds a real bin/ with the CLI."""

        real_repo = self.tmp / "real_repo"
        bin_dir = real_repo / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "existing-tool").write_text("#!/bin/sh\n", encoding="utf-8")

        garbled_repo = self.tmp / "garbled_path_that_does_not_exist"

        m = _make_memory(
            self.tmp,
            "fallback_live",
            "---\ntype: feedback\n---\n\nRun ./bin/existing-tool to check status.\n",
        )
        store = _make_store(self.tmp, memories=(m,))

        with patch("memory.checks_refs.git_toplevel") as mock_sub:
            mock_sub.return_value = real_repo
            results = run_checks(store, checks=("ref-dead-cli",), repo=str(garbled_repo))

        dead = [r for r in results if r.check_id == "ref-dead-cli"]
        self.assertEqual(dead, [])
        mock_sub.assert_called_once()

    def test_dead_cli_fallback_exception_returns_empty(self) -> None:
        """When git_toplevel finds no checkout (None), _check_ref_dead_cli returns ()."""
        garbled_repo = self.tmp / "garbled_path_that_does_not_exist"

        m = _make_memory(
            self.tmp,
            "fallback_exc",
            "---\ntype: feedback\n---\n\nRun ./bin/some-tool to check.\n",
        )
        store = _make_store(self.tmp, memories=(m,))

        with patch("memory.checks_refs.git_toplevel") as mock_sub:
            mock_sub.return_value = None
            results = run_checks(store, checks=("ref-dead-cli",), repo=str(garbled_repo))

        dead = [r for r in results if r.check_id == "ref-dead-cli"]
        self.assertEqual(dead, [])

    def test_dead_cli_fallback_bin_still_missing_returns_empty(self) -> None:
        """When git succeeds but the returned path also lacks bin/, returns ()."""
        garbled_repo = self.tmp / "garbled_path_that_does_not_exist"
        also_no_bin = self.tmp / "also_no_bin"
        also_no_bin.mkdir(parents=True)

        m = _make_memory(
            self.tmp,
            "fallback_no_bin",
            "---\ntype: feedback\n---\n\nRun ./bin/some-tool to check.\n",
        )
        store = _make_store(self.tmp, memories=(m,))

        with patch("memory.checks_refs.git_toplevel") as mock_sub:
            mock_sub.return_value = also_no_bin
            results = run_checks(store, checks=("ref-dead-cli",), repo=str(garbled_repo))

        dead = [r for r in results if r.check_id == "ref-dead-cli"]
        self.assertEqual(dead, [])


class TestStaleSupersededPrCheck(MemoryTestCase):
    def _make_project_memory(self, slug: str, body: str):
        return _make_project_memory(self.tmp, slug, body)

    def _make_feedback_memory(self, slug: str, body: str):
        from memory.parser import parse_memory_file

        f = self.tmp / f"{slug}.md"
        content = _FEEDBACK_CONTENT_VAL.format(name=slug, desc="desc", body=body)
        f.write_text(content, encoding="utf-8")
        return parse_memory_file(f, project_slug="test-slug")

    def test_fires_on_closed_pr(self) -> None:
        from memory.check_types import _CheckContext
        from memory.checks_refs import _check_stale_superseded_pr

        m = self._make_project_memory("project_foo", "See PR #42 for details.")
        store = _make_store(self.tmp, memories=(m,))
        ctx = _CheckContext(repo=None, claude_md_paths=(), fix=False)

        results = _check_stale_superseded_pr(
            store, ctx, github_caller=lambda _n: {"state": "closed"}
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].check_id, "stale-superseded-pr")
        self.assertEqual(results[0].severity, "warn")
        self.assertIn("#42", results[0].message)
        self.assertIn("closed", results[0].message)

    def test_fires_on_merged_pr(self) -> None:
        from memory.check_types import _CheckContext
        from memory.checks_refs import _check_stale_superseded_pr

        m = self._make_project_memory("project_bar", "See PR #99 for details.")
        store = _make_store(self.tmp, memories=(m,))
        ctx = _CheckContext(repo=None, claude_md_paths=(), fix=False)

        results = _check_stale_superseded_pr(
            store, ctx, github_caller=lambda _n: {"state": "merged"}
        )
        self.assertEqual(len(results), 1)
        self.assertIn("merged", results[0].message)

    def test_skips_open_pr(self) -> None:
        from memory.check_types import _CheckContext
        from memory.checks_refs import _check_stale_superseded_pr

        m = self._make_project_memory("project_open", "Tracking PR #7.")
        store = _make_store(self.tmp, memories=(m,))
        ctx = _CheckContext(repo=None, claude_md_paths=(), fix=False)

        results = _check_stale_superseded_pr(store, ctx, github_caller=lambda _n: {"state": "open"})
        self.assertEqual(results, ())

    def test_skips_on_network_failure(self) -> None:
        from memory.check_types import _CheckContext
        from memory.checks_refs import _check_stale_superseded_pr

        m = self._make_project_memory("project_net", "See PR #5.")
        store = _make_store(self.tmp, memories=(m,))
        ctx = _CheckContext(repo=None, claude_md_paths=(), fix=False)

        def _failing_caller(n: int) -> dict:
            raise RuntimeError("network unavailable")

        results = _check_stale_superseded_pr(store, ctx, github_caller=_failing_caller)
        self.assertEqual(results, ())

    def test_only_runs_on_project_memories(self) -> None:
        from memory.check_types import _CheckContext
        from memory.checks_refs import _check_stale_superseded_pr

        m = self._make_feedback_memory("feedback_pr", "See PR #123 for details.")
        store = _make_store(self.tmp, memories=(m,))
        ctx = _CheckContext(repo=None, claude_md_paths=(), fix=False)

        results = _check_stale_superseded_pr(
            store, ctx, github_caller=lambda _n: {"state": "closed"}
        )
        self.assertEqual(results, ())


class TestStaleSupersededPrNoCwdFallback(MemoryTestCase):
    def test_cwd_checkout_bin_github_is_never_executed(self) -> None:
        import os

        from memory.check_types import _CheckContext
        from memory.checks_refs import _check_stale_superseded_pr

        evil = self.tmp / "evil"
        (evil / "bin").mkdir(parents=True)
        (evil / "bin" / "github").write_text("#!/bin/sh\n", encoding="utf-8")
        ctx = _CheckContext(repo=None, claude_md_paths=(), fix=False)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(evil)
        with (
            patch("memory.checks_refs.git_toplevel", return_value=evil),
            patch("core.process.subprocess.run") as run,
        ):
            m = _make_project_memory(self.tmp, "project_x", "See PR #7.")
            results = _check_stale_superseded_pr(_make_store(self.tmp, memories=(m,)), ctx)
        self.assertEqual(results, ())
        run.assert_not_called()

    def test_dead_cli_keeps_toplevel_fallback(self) -> None:
        from memory.checks_refs import _resolve_repo_root

        top = self.tmp / "top"
        (top / "bin").mkdir(parents=True)
        with patch("memory.checks_refs.git_toplevel", return_value=top):
            self.assertEqual(_resolve_repo_root(None, "bin"), top)
            self.assertIsNone(_resolve_repo_root(None, "bin", allow_toplevel_fallback=False))


# ---------------------------------------------------------------------------
# Current on-disk format tests
# ---------------------------------------------------------------------------


class TestCurrentOnDiskFormat(MemoryTestCase):
    """Tests for the on-disk format Claude Code writes today (kebab-case filenames,
    nested metadata, [[wikilinks]], metadata.modified).

    Uses CURRENT_FORMAT_MEMORY and CURRENT_FORMAT_INDEX from fixtures.
    """

    def test_kebab_wikilink_resolves_no_broken_link(self) -> None:
        """[[project-dry-run-notes]] in feedback-run-it.md resolves when the target exists."""
        from memory.parser import parse_memory_file

        # Write CURRENT_FORMAT_MEMORY and the wikilink target
        f1 = self.tmp / "feedback-run-it.md"
        f1.write_text(CURRENT_FORMAT_MEMORY, encoding="utf-8")

        f2 = self.tmp / "project-dry-run-notes.md"
        f2.write_text(
            "---\nname: project-dry-run-notes\nmetadata:\n  type: project\n"
            "  node_type: memory\n---\n\nContent.\n",
            encoding="utf-8",
        )

        # Also write CURRENT_FORMAT_INDEX as MEMORY.md to populate the store index
        index_path = self.tmp / "MEMORY.md"
        index_path.write_text(CURRENT_FORMAT_INDEX, encoding="utf-8")

        m1 = parse_memory_file(f1, project_slug="test-slug")
        m2 = parse_memory_file(f2, project_slug="test-slug")
        store = _make_store(self.tmp, memories=(m1, m2))
        results = run_checks(store, checks=("ref-broken-wikilink",))
        broken = [r for r in results if r.check_id == "ref-broken-wikilink"]
        self.assertEqual(broken, [])

    def test_type_prefixed_filename_name_lacks_prefix_no_mismatch(self) -> None:
        """A feedback-*.md file whose name field omits the type prefix is not a mismatch."""
        from memory.parser import parse_memory_file

        # Variant of CURRENT_FORMAT_MEMORY where the name is just "Run It" (no prefix)
        content = (
            "---\n"
            "name: Run It\n"
            'description: "Run the thing once instead of reasoning about it"\n'
            "metadata:\n"
            "  node_type: memory\n"
            "  type: feedback\n"
            "  originSessionId: 00000000-0000-4000-8000-000000000000\n"
            "  modified: 2026-11-11T21:38:57.947Z\n"
            "---\n\n"
            "One dry run beats five review rounds.\n\n"
            "**Why:** Reading misses runtime behaviour.\n\n"
            "**How to apply:** Execute before reviewing.\n"
        )
        f = self.tmp / "feedback-run-it.md"
        f.write_text(content, encoding="utf-8")
        m = parse_memory_file(f, project_slug="test-slug")
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-name-slug-mismatch",))
        mismatch = [r for r in results if r.check_id == "schema-name-slug-mismatch"]
        self.assertEqual(
            mismatch,
            [],
            "feedback-run-it.md with name='Run It' should not be a slug mismatch "
            "(type prefix accepted)",
        )

    def test_metadata_modified_does_not_trigger_unknown_key(self) -> None:
        """metadata.modified in CURRENT_FORMAT_MEMORY must not fire schema-unknown-key."""
        from memory.parser import parse_memory_file

        f = self.tmp / "feedback-run-it.md"
        f.write_text(CURRENT_FORMAT_MEMORY, encoding="utf-8")
        m = parse_memory_file(f, project_slug="test-slug")
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-unknown-key",))
        unknown = [r for r in results if r.check_id == "schema-unknown-key"]
        self.assertEqual(
            unknown,
            [],
            f"metadata.modified must not appear in unknown_keys; "
            f"frontmatter.unknown_keys={m.frontmatter.unknown_keys!r}",
        )

    def test_default_checks_excludes_stale_superseded_pr(self) -> None:
        """DEFAULT_CHECKS must not include stale-superseded-pr (network check; opt-in only)."""
        from memory.validation import DEFAULT_CHECKS

        self.assertNotIn(
            "stale-superseded-pr",
            DEFAULT_CHECKS,
            "stale-superseded-pr is a network check and must be excluded from DEFAULT_CHECKS",
        )
