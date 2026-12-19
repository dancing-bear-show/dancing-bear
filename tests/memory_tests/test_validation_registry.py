"""Covers CHECK_REGISTRY completeness, the run_checks contract, and exit-code mapping."""

from __future__ import annotations

import unittest
from typing import ClassVar
from unittest.mock import patch

from memory.check_types import CheckResult
from memory.models import MemoryStore
from memory.validation import CHECK_REGISTRY, run_checks
from tests.memory_tests.fixtures import MemoryTestCase
from tests.memory_tests.validation_helpers import _make_memory, _make_store

# ---------------------------------------------------------------------------
# CHECK_REGISTRY completeness assertions
# ---------------------------------------------------------------------------


class TestCheckRegistryCompleteness(unittest.TestCase):
    EXPECTED_CHECK_IDS: ClassVar[set[str]] = {
        "staleness",
        "index-orphan",
        "index-dangling",
        "index-duplicate-entry",
        "index-duplicate-section",
        "index-hook-drift",
        "contradiction-topic-overlap",
        "schema-no-frontmatter",
        "schema-missing-type",
        "schema-unparseable",
        "schema-ambiguous",
        "schema-flat-dialect",
        "schema-unknown-key",
        "schema-name-slug-mismatch",
        "ref-broken-wikilink",
        "ref-dead-path",
        "ref-dead-cli",
        "stale-superseded-pr",
    }

    FORBIDDEN_CHECK_IDS: ClassVar[set[str]] = {
        "duplicate-pr",
        "contradiction-fix",
        "graduate",
    }

    def test_all_expected_checks_registered(self) -> None:
        for check_id in self.EXPECTED_CHECK_IDS:
            with self.subTest(check_id=check_id):
                self.assertIn(
                    check_id,
                    CHECK_REGISTRY,
                    f"Expected check {check_id!r} missing from CHECK_REGISTRY",
                )

    def test_phase2_checks_not_registered(self) -> None:
        """Checks that must never appear in CHECK_REGISTRY (invalid / removed concepts)."""
        for check_id in self.FORBIDDEN_CHECK_IDS:
            with self.subTest(check_id=check_id):
                self.assertNotIn(
                    check_id,
                    CHECK_REGISTRY,
                    f"Check {check_id!r} must not be in CHECK_REGISTRY",
                )

    def test_check_registry_contains_only_callables(self) -> None:
        for check_id, fn in CHECK_REGISTRY.items():
            with self.subTest(check_id=check_id):
                self.assertTrue(callable(fn), f"CHECK_REGISTRY[{check_id!r}] must be callable")


# ---------------------------------------------------------------------------
# run_checks contract
# ---------------------------------------------------------------------------


class TestRunChecksContract(MemoryTestCase):
    def test_returns_tuple(self) -> None:
        store = _make_store(self.tmp)
        result = run_checks(store)
        self.assertIsInstance(result, tuple)

    def test_empty_store_returns_empty_or_info_only(self) -> None:
        store = _make_store(self.tmp)
        result = run_checks(store)
        non_info = [r for r in result if r.severity not in ("info",)]
        self.assertEqual(
            len(non_info),
            0,
            f"Empty store should produce no warn/error findings, got {non_info}",
        )

    def test_unknown_check_id_raises_value_error(self) -> None:
        store = _make_store(self.tmp)
        with self.assertRaises(ValueError) as ctx:
            run_checks(store, checks=("nonexistent-check-id",))
        self.assertIn("unknown check id", str(ctx.exception))

    def test_check_result_fields_present(self) -> None:
        """Every CheckResult in any result set must have all required fields."""
        m = _make_memory(
            self.tmp,
            "orphan_test",
            "---\nmetadata:\n  type: feedback\n  node_type: memory\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,), index_entries=(), index_path=None)
        results = run_checks(store, checks=("index-orphan",))

        for r in results:
            with self.subTest(r=r):
                self.assertIsInstance(r, CheckResult)
                self.assertIn(r.check_id, CHECK_REGISTRY)
                self.assertIn(r.severity, ("error", "warn", "info"))
                self.assertIsInstance(r.target, str)
                self.assertIsInstance(r.message, str)
                self.assertIsInstance(r.fixable, bool)
                self.assertTrue(r.detail is None or isinstance(r.detail, str))

    def test_subset_checks_respected(self) -> None:
        store = _make_store(self.tmp)
        results = run_checks(store, checks=("staleness",))
        check_ids = {r.check_id for r in results}
        self.assertLessEqual(
            check_ids,
            {"staleness"},
            f"Got unexpected check ids: {check_ids - {'staleness'}}",
        )


# ---------------------------------------------------------------------------
# Exit-code mapping contract
# ---------------------------------------------------------------------------


class TestExitCodeMapping(MemoryTestCase):
    """The exit-code contract is: 0=no warn/error, 1=warn only, 2=any error."""

    def _exit_code_for(self, results: tuple[CheckResult, ...]) -> int:
        severities = {r.severity for r in results}
        if "error" in severities:
            return 2
        if "warn" in severities:
            return 1
        return 0

    def test_exit_code_mapping(self) -> None:
        cases = [("clean", 0), ("warn_only", 1), ("has_error", 2)]
        for fixture_kind, expected_code in cases:
            with self.subTest(fixture_kind=fixture_kind):
                if fixture_kind == "clean":
                    store = _make_store(self.tmp)
                    results = run_checks(store)
                    code = self._exit_code_for(results)
                elif fixture_kind == "warn_only":
                    m = _make_memory(
                        self.tmp,
                        "orphan_warn",
                        "---\nmetadata:\n  type: feedback\n  node_type: memory\n---\n\n**Why:** T.\n\n**How to apply:** T.\n",
                    )
                    store = _make_store(self.tmp, memories=(m,))
                    results = run_checks(store, checks=("index-orphan",))
                    code = self._exit_code_for(results)
                elif fixture_kind == "has_error":
                    error_result = CheckResult(
                        check_id="staleness",
                        severity="error",
                        target="test-slug",
                        message="simulated error",
                        fixable=False,
                    )
                    code = self._exit_code_for((error_result,))
                else:
                    raise ValueError(f"Unknown fixture_kind: {fixture_kind!r}")

                self.assertEqual(
                    code,
                    expected_code,
                    f"Expected exit code {expected_code} for {fixture_kind!r}, got {code}",
                )


# ---------------------------------------------------------------------------
# run_checks: repo from store.inferred_repo
# ---------------------------------------------------------------------------


class TestRunChecksGivenRepo(MemoryTestCase):
    def test_repo_inferred_from_store(self) -> None:
        """When repo kwarg is None and store.inferred_repo is set, it must be used."""
        repo_dir = self.tmp / "inferred_repo"
        (repo_dir / "bin").mkdir(parents=True)
        (repo_dir / "bin" / "live-tool").write_text("#!/bin/sh\n", encoding="utf-8")

        m = _make_memory(
            self.tmp,
            "inferred_repo_mem",
            "---\ntype: feedback\n---\n\nRun ./bin/dead-cli to check.\n",
        )
        store = MemoryStore(
            project_slug="test-slug",
            root=str(self.tmp),
            memories=(m,),
            non_memory_files=(),
            index_path=None,
            index_entries=(),
            inferred_repo=str(repo_dir),
            is_worktree_slug=False,
        )
        results = run_checks(store, checks=("ref-dead-cli",))
        dead = [r for r in results if r.check_id == "ref-dead-cli"]
        self.assertEqual(len(dead), 1)
        self.assertIn("dead-cli", dead[0].message)

    def test_repo_kwarg_takes_precedence_over_inferred(self) -> None:
        """When both repo kwarg and store.inferred_repo are set, repo kwarg wins."""
        inferred_dir = self.tmp / "inferred"
        kwarg_dir = self.tmp / "kwarg_repo"
        (inferred_dir / "bin").mkdir(parents=True)
        (kwarg_dir / "bin").mkdir(parents=True)
        (kwarg_dir / "bin" / "the-cli").write_text("#!/bin/sh\n", encoding="utf-8")

        m = _make_memory(
            self.tmp,
            "kwarg_repo_mem",
            "---\ntype: feedback\n---\n\nRun ./bin/the-cli to check.\n",
        )
        store = MemoryStore(
            project_slug="test-slug",
            root=str(self.tmp),
            memories=(m,),
            non_memory_files=(),
            index_path=None,
            index_entries=(),
            inferred_repo=str(inferred_dir),
            is_worktree_slug=False,
        )
        results_kwarg = run_checks(store, checks=("ref-dead-cli",), repo=str(kwarg_dir))
        dead_kwarg = [r for r in results_kwarg if r.check_id == "ref-dead-cli"]
        self.assertEqual(dead_kwarg, [])

        results_inferred = run_checks(store, checks=("ref-dead-cli",))
        dead_inferred = [r for r in results_inferred if r.check_id == "ref-dead-cli"]
        self.assertEqual(len(dead_inferred), 1)

    def test_claude_md_explicit_paths_override_default_discovery(self) -> None:
        """When claude_md kwarg is given, default CLAUDE.md path discovery is skipped."""
        repo_dir = self.tmp / "repo"
        repo_dir.mkdir()
        (repo_dir / "CLAUDE.md").write_text("Use `worktree` isolation.\n", encoding="utf-8")
        nonexistent_path = str(self.tmp / "DOES_NOT_EXIST.md")

        m = _make_memory(
            self.tmp,
            "override_claude_md",
            "---\ntype: feedback\n---\n\nAlways use `worktree`.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(
            store,
            checks=("contradiction-topic-overlap",),
            repo=str(repo_dir),
            claude_md=(nonexistent_path,),
        )
        overlaps = [r for r in results if r.check_id == "contradiction-topic-overlap"]
        self.assertEqual(overlaps, [])


# ---------------------------------------------------------------------------
# Sad-path additions
# ---------------------------------------------------------------------------


class TestRunChecksUnknownCheckId(MemoryTestCase):
    """run_checks raises ValueError immediately for any unrecognised check id."""

    def test_mixed_known_and_unknown_raises(self) -> None:
        store = _make_store(self.tmp)
        with self.assertRaises(ValueError) as ctx:
            run_checks(store, checks=("staleness", "totally-bogus-id"))
        self.assertIn("unknown check id", str(ctx.exception))


class TestRunChecksCheckRaisesBecomesErrorFinding(MemoryTestCase):
    """A check function that raises must be captured as an error-severity CheckResult."""

    def test_crashing_check_yields_error_result_not_exception(self) -> None:
        store = _make_store(self.tmp)

        def _exploding_check(s, ctx):
            raise RuntimeError("simulated internal failure")

        with patch.dict("memory.validation.CHECK_REGISTRY", {"staleness": _exploding_check}):
            results = run_checks(store, checks=("staleness",))

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].severity, "error")
        self.assertEqual(results[0].check_id, "staleness")
        self.assertIn("simulated internal failure", results[0].message)
