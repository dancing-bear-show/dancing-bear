"""Tests for fix-result aggregation, its handler and end-to-end wrapper run.

Tests for workflow.review_ids and its three ``./bin/workflow`` subcommands.

These checks were Python snippets embedded in review-fix-threads.yaml that no
test ever ran. Every rule here records a real failure on PR #391: shifted and
fabricated thread ids, swapped ids on a shared (path, line), and result keys
that collide or are unsafe as filenames. The fix-index and aggregate checks key
on PR #400's ``id`` / ``file_id`` scheme (core.copilot_overview).
"""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404 - runs the repo's own ./bin/workflow wrapper
from typing import Any

from core.overview_paths import file_id as parser_file_id
from tests.fixtures import bin_path, repo_root
from tests.workflow_tests.helpers.review_ids import (
    _WRAPPER_TIMEOUT_S,
    REAL_ID_A,
    REAL_ID_B,
    REAL_ID_TRAILING_DASH,
    UNLINKED_A,
    UNLINKED_B,
    _call,
    _entry,
    _ids,
    _index,
    _JsonFiles,
)
from workflow.cli_dispatch_review import _cmd_aggregate_fix_results
from workflow.review_fix_results import aggregate_fix_results

# ---------------------------------------------------------------------------
# fix-aggregate
# ---------------------------------------------------------------------------


def _result(finding_id: str, thread_id: str | None, **overrides: object) -> dict[str, Any]:
    """A thread-fixer result object with a passing fix, overridable per field."""
    base: dict[str, Any] = {
        "id": finding_id,
        "thread_id": thread_id,
        "action": "fixed",
        "files_changed": ["src/a.py"],
        "tests_added": [f"tests/test_{parser_file_id(finding_id)}.py"],
        "test_result": "pass",
    }
    base.update(overrides)
    return base


class _Aggregate(_JsonFiles):
    """An index with two threaded findings and two unlinked (null-thread) ones
    whose ids sanitise to the same characters. The threaded pair is anchored
    to src/b.py, the unlinked pair to src/a.py."""

    def setUp(self) -> None:
        super().setUp()
        self.fixes = self.root / "fixes"
        self.fixes.mkdir()
        self.index = self._write_index("src/b.py", "src/a.py")

    def _write_index(self, *paths: str) -> str:
        return self.write(
            "fix-index.json",
            _index(
                [
                    _entry(REAL_ID_A, thread_id=REAL_ID_A),
                    _entry(REAL_ID_TRAILING_DASH, thread_id=REAL_ID_TRAILING_DASH),
                ],
                _ids(UNLINKED_A, UNLINKED_B),
                paths=paths,
            ),
        )

    def _write_result(self, stem: str, doc: object) -> None:
        (self.fixes / f"{stem}.json").write_text(json.dumps(doc), encoding="utf-8")

    def _write_for(self, finding_id: str, doc: object) -> None:
        self._write_result(parser_file_id(finding_id), doc)

    def _write_all_valid(self) -> None:
        self._write_for(REAL_ID_A, _result(REAL_ID_A, REAL_ID_A, files_changed=["src/b.py"]))
        self._write_for(
            REAL_ID_TRAILING_DASH,
            _result(
                REAL_ID_TRAILING_DASH, REAL_ID_TRAILING_DASH, action="rejected", files_changed=[]
            ),
        )
        self._write_for(UNLINKED_A, _result(UNLINKED_A, None))
        self._write_for(UNLINKED_B, _result(UNLINKED_B, None, files_changed=["src/a.py"]))

    def _merged(self) -> dict[str, Any]:
        return aggregate_fix_results(self.index, self.fixes).to_json()


class TestAggregateFixResults(_Aggregate):
    def test_all_valid_results_are_credited_in_index_order(self) -> None:
        self._write_all_valid()
        doc = self._merged()
        self.assertEqual((doc["total_expected"], doc["total_results"]), (4, 4))
        self.assertEqual(
            [r["id"] for r in doc["results"]],
            [REAL_ID_A, REAL_ID_TRAILING_DASH, UNLINKED_A, UNLINKED_B],
        )
        self.assertEqual(
            (doc["missing_results"], doc["key_mismatches"], doc["failed_tests"]), ([], [], [])
        )
        self.assertEqual(doc["by_action"], {"fixed": 3, "rejected": 1, "moot": 0, "deferred": 0})
        # REAL_ID_TRAILING_DASH is "rejected"; its tests_added must not be folded in
        # even though the fixture leaves that field at its "fixed" default.
        test_files = sorted(
            f"tests/test_{parser_file_id(i)}.py" for i in (REAL_ID_A, UNLINKED_A, UNLINKED_B)
        )
        self.assertEqual(doc["files_changed"], ["src/a.py", "src/b.py", *test_files])

    def test_test_files_are_committed_with_their_fix(self) -> None:
        """Dry run on PR #405: the fixer listed only the src file in
        files_changed and its test as a test id, so commit-and-push -- which
        stages exactly files_changed -- would have pushed the fix without
        its tests. The test file must be in the list."""
        self.index = self._write_index("src/b.py", "src/core/dryrun_sample.py")
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/core/dryrun_sample.py"],
                tests_added=[
                    "tests/core_tests/test_dryrun_sample.py::TestX::test_rejects_bool",
                    "tests/core_tests/test_dryrun_sample.py::TestX::test_accepts_int",
                ],
            ),
        )
        self.assertEqual(
            self._merged()["files_changed"],
            ["src/core/dryrun_sample.py", "tests/core_tests/test_dryrun_sample.py"],
        )

    def test_rejected_results_tests_added_is_not_staged(self) -> None:
        """A rejected/moot/deferred result did not touch its test file --
        crediting tests_added from it would stage a file the fixer never
        wrote. PR #406 review: the _write_all_valid fixture already had a
        rejected result carrying a leftover tests_added value and it was
        (before this fix) folded into files_changed anyway."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                action="rejected",
                files_changed=[],
                tests_added=["tests/unrelated/test_untouched.py::T::test_y"],
            ),
        )
        self.assertEqual(self._merged()["files_changed"], [])

    def test_non_fixed_files_changed_is_not_authorized(self) -> None:
        """PR #406 round 5: check-unlisted subtracts this list from the dirty
        set, so a path listed by a moot/rejected result could never be
        reported as an unlisted edit. Only fixed results may authorize a
        commit; an edit a non-fixed result really made stays unlisted and
        fails the gate."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                action="moot",
                files_changed=["src/sneaky.py"],
                tests_added=["tests/unrelated/test_untouched.py::T::test_y"],
            ),
        )
        self._write_for(
            UNLINKED_B, _result(UNLINKED_B, None, files_changed=["src/a.py"], tests_added=[])
        )
        self.assertEqual(self._merged()["files_changed"], ["src/a.py"])

    def test_source_file_outside_the_fixers_scope_is_not_authorized(self) -> None:
        """PR #406 round 7: a fixed result could list any safe path, pass
        check-paths, and have check-unlisted subtract it -- so a compromised
        fixer's edit to an unrelated source file was committed. Only the
        group's own file and tests/ paths are authorized."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py", "src/other.py"],
                tests_added=["tests/x/test_a.py::T::t"],
            ),
        )
        doc = self._merged()
        self.assertEqual(doc["files_changed"], ["src/a.py", "tests/x/test_a.py"])
        self.assertEqual(doc["out_of_scope_paths"], [{"id": UNLINKED_A, "path": "src/other.py"}])

    def test_unsafe_test_ids_never_reach_the_readable_lists(self) -> None:
        """PR #406 round 13: results stay verbatim and verify-fixes read
        every tests_added id from disk, so ../../.envrc::x was a file-read
        instruction. Only validated ids are published for reading."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py"],
                tests_added=[
                    "tests/x/test_a.py::T::t",
                    "../../.envrc::x",
                    "/etc/passwd::t",
                    ".claude/hooks/test_h.py::T::t",
                ],
            ),
        )
        doc = self._merged()
        self.assertEqual(doc["tests_added"], ["tests/x/test_a.py::T::t"])
        self.assertEqual(doc["tests_by_result"], {UNLINKED_A: ["tests/x/test_a.py::T::t"]})
        self.assertEqual(
            sorted(r["test"] for r in doc["rejected_tests_added"]),
            ["../../.envrc::x", ".claude/hooks/test_h.py::T::t", "/etc/passwd::t"],
        )

    def test_non_fixed_results_publish_no_tests(self) -> None:
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                action="rejected",
                files_changed=[],
                tests_added=["tests/x/test_a.py::T::t"],
            ),
        )
        doc = self._merged()
        self.assertEqual((doc["tests_added"], doc["tests_by_result"]), ([], {}))

    def test_unrelated_test_file_is_out_of_scope(self) -> None:
        """PR #406 round 12: every path under tests/ was authorized, so a
        fixer could edit tests/other.py, list it, and have it committed.
        Only the test files its own tests_added ids name are in scope."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py", "tests/x/test_a.py", "tests/other.py"],
                tests_added=["tests/x/test_a.py::T::t"],
            ),
        )
        doc = self._merged()
        self.assertEqual(doc["files_changed"], ["src/a.py", "tests/x/test_a.py"])
        self.assertEqual(doc["out_of_scope_paths"], [{"id": UNLINKED_A, "path": "tests/other.py"}])

    def test_another_groups_file_is_out_of_scope(self) -> None:
        """src/b.py belongs to the threaded group; the unlinked group's fixer
        may not claim it."""
        self._write_for(
            UNLINKED_A, _result(UNLINKED_A, None, files_changed=["src/b.py"], tests_added=[])
        )
        doc = self._merged()
        self.assertEqual(doc["files_changed"], [])
        self.assertEqual(doc["out_of_scope_paths"], [{"id": UNLINKED_A, "path": "src/b.py"}])

    def test_extra_paths_widen_only_their_own_groups_scope(self) -> None:
        """PR 604: a blocking sweep finding sat in a file no group owned, so
        the orchestrator edited it by hand and check-unlisted refused the
        commit. refix-dispatch now names that file in extra_paths; it is
        authorized for that group's findings and no other's."""
        index = _index(_ids(UNLINKED_A), _ids(UNLINKED_B), paths=("src/a.py", "src/b.py"))
        index["items"][0]["data"]["extra_paths"] = ["src/c.py"]
        self.index = self.write("fix-index.json", index)
        self._write_for(
            UNLINKED_A,
            _result(UNLINKED_A, None, files_changed=["src/a.py", "src/c.py"], tests_added=[]),
        )
        self._write_for(
            UNLINKED_B,
            _result(UNLINKED_B, None, files_changed=["src/b.py", "src/c.py"], tests_added=[]),
        )
        doc = self._merged()
        self.assertEqual(doc["files_changed"], ["src/a.py", "src/b.py", "src/c.py"])
        self.assertEqual(doc["out_of_scope_paths"], [{"id": UNLINKED_B, "path": "src/c.py"}])

    def test_unsafe_extra_path_is_never_authorized(self) -> None:
        index = _index(_ids(UNLINKED_A), paths=("src/a.py",))
        index["items"][0]["data"]["extra_paths"] = ["../outside.py"]
        self.index = self.write("fix-index.json", index)
        self._write_for(
            UNLINKED_A,
            _result(UNLINKED_A, None, files_changed=["src/a.py", "../outside.py"], tests_added=[]),
        )
        self.assertEqual(self._merged()["files_changed"], ["src/a.py"])

    def test_group_with_no_file_authorizes_only_tests(self) -> None:
        self.index = self.write(
            "fix-index.json",
            {
                "total": 1,
                "items": [{"index": "0", "data": {"path": None, "threads": _ids(UNLINKED_A)}}],
            },
        )
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py"],
                tests_added=["tests/x/test_a.py::T::t"],
            ),
        )
        doc = self._merged()
        self.assertEqual(doc["files_changed"], ["tests/x/test_a.py"])
        self.assertEqual(doc["out_of_scope_paths"], [{"id": UNLINKED_A, "path": "src/a.py"}])

    def test_protected_test_path_is_never_authorized(self) -> None:
        """A test id is the one route a file could take around files_changed.
        A "test" outside tests/ is outside the fixer's scope: it is reported,
        and left off files_changed so check-unlisted refuses the edit."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py"],
                tests_added=[".claude/hooks/test_x.py::T::t"],
            ),
        )
        doc = self._merged()
        self.assertNotIn(".claude/hooks/test_x.py", doc["files_changed"])
        self.assertIn(
            {"id": UNLINKED_A, "path": ".claude/hooks/test_x.py"}, doc["out_of_scope_paths"]
        )

    def test_non_path_test_ids_are_not_guessed_into_paths(self) -> None:
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py"],
                tests_added=["tests.core_tests.test_x.TestX.test_y", "", "::orphan", 7],
            ),
        )
        self.assertEqual(self._merged()["files_changed"], ["src/a.py"])

    def test_nested_safe_test_path_is_folded_in(self) -> None:
        """A multi-segment path built entirely from safe characters still
        reaches files_changed -- the allowlist must not over-reject."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py"],
                tests_added=["tests/workflow_tests/sub-dir/test_x.py::T::test_y"],
            ),
        )
        self.assertIn("tests/workflow_tests/sub-dir/test_x.py", self._merged()["files_changed"])

    def test_shell_metacharacter_test_ids_are_rejected(self) -> None:
        """A test id containing shell metacharacters must not reach
        files_changed: commit-and-push interpolates files_changed into shell
        command text (``git add <file1> <file2> ...``), not an argv array, so
        an unrejected ``$(...)`` or backtick would execute on staging."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/a.py"],
                tests_added=[
                    "tests/$(id).py::T::test",
                    "tests/`id`.py::T::test",
                    "tests/../../etc/passwd.py::T::test",
                    "tests/a b.py::T::test",
                    "tests/te;st.py::T::test",
                ],
            ),
        )
        self.assertEqual(self._merged()["files_changed"], ["src/a.py"])

    def test_shell_metacharacter_files_changed_are_rejected(self) -> None:
        """A reported files_changed entry gets the same safe-path contract as
        a tests_added id: it too is fixer/LLM-authored text that reaches
        commit-and-push's shell-interpolated ``check-paths <...>`` and
        ``git add <...>`` before check-paths runs over the built list, so an
        unrejected ``$(...)``, backtick, or embedded whitespace must not
        survive aggregation."""
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=[
                    "src/a.py",
                    "src/$(id).py",
                    "src/`id`.py",
                    "src/../../etc/passwd",
                    "src/a b.py",
                    "src/te;st.py",
                ],
                tests_added=[],
            ),
        )
        self.assertEqual(self._merged()["files_changed"], ["src/a.py"])

    def test_safe_nested_files_changed_still_reaches_the_list(self) -> None:
        """The contract must not over-reject: a plain multi-segment path
        built from safe characters is still credited."""
        self.index = self._write_index("src/b.py", "src/workflow/sub-dir/mod_1.py")
        self._write_for(
            UNLINKED_A,
            _result(
                UNLINKED_A,
                None,
                files_changed=["src/workflow/sub-dir/mod_1.py"],
                tests_added=[],
            ),
        )
        self.assertEqual(self._merged()["files_changed"], ["src/workflow/sub-dir/mod_1.py"])

    def test_null_thread_findings_reconcile_on_id(self) -> None:
        """Reconciling on thread_id would look for null.json and lose both."""
        self._write_for(UNLINKED_A, _result(UNLINKED_A, None))
        self._write_for(UNLINKED_B, _result(UNLINKED_B, None))
        doc = self._merged()
        self.assertEqual([r["id"] for r in doc["results"]], [UNLINKED_A, UNLINKED_B])

    def test_missing_results_lists_ids(self) -> None:
        self._write_all_valid()
        (self.fixes / f"{parser_file_id(UNLINKED_B)}.json").unlink()
        (self.fixes / f"{parser_file_id(REAL_ID_A)}.json").unlink()
        self.assertEqual(self._merged()["missing_results"], [REAL_ID_A, UNLINKED_B])

    def assert_mismatch(self, stem: str, doc: object, reason: str) -> dict[str, Any]:
        self._write_all_valid()
        self._write_result(stem, doc)
        merged = self._merged()
        self.assertEqual([m["file"] for m in merged["key_mismatches"]], [f"{stem}.json"])
        self.assertIn(reason, merged["key_mismatches"][0]["reason"])
        return merged

    def test_missing_in_file_id_is_a_mismatch_never_backfilled(self) -> None:
        result = _result(UNLINKED_A, None)
        del result["id"]
        merged = self.assert_mismatch(parser_file_id(UNLINKED_A), result, "id field is missing")
        self.assertEqual(merged["missing_results"], [UNLINKED_A])
        self.assertNotIn(UNLINKED_A, [r.get("id") for r in merged["results"]])

    def test_in_file_id_equal_to_filename_is_a_mismatch(self) -> None:
        """The file_id is not the id: an id copied from the filename fails."""
        stem = parser_file_id(UNLINKED_A)
        merged = self.assert_mismatch(stem, _result(stem, None), "id field does not equal")
        self.assertEqual(merged["missing_results"], [UNLINKED_A])

    def test_in_file_id_names_another_finding(self) -> None:
        merged = self.assert_mismatch(
            parser_file_id(UNLINKED_A), _result(UNLINKED_B, None), "id field does not equal"
        )
        self.assertEqual(merged["key_mismatches"][0]["id_in_file"], UNLINKED_B)
        self.assertEqual(merged["missing_results"], [UNLINKED_A])

    def test_thread_id_differs_from_index(self) -> None:
        for finding_id, thread_id in (
            (UNLINKED_A, REAL_ID_A),
            (REAL_ID_A, None),
            (REAL_ID_A, REAL_ID_B),
        ):
            with self.subTest(finding_id=finding_id, thread_id=thread_id):
                merged = self.assert_mismatch(
                    parser_file_id(finding_id),
                    _result(finding_id, thread_id),
                    "thread_id does not equal",
                )
                self.assertEqual(merged["missing_results"], [finding_id])

    def test_stray_file_is_a_mismatch_not_a_missing_finding(self) -> None:
        merged = self.assert_mismatch("null", _result(UNLINKED_A, None), "not a file_id")
        self.assertEqual(merged["missing_results"], [])

    def test_unreadable_result_is_a_mismatch(self) -> None:
        for doc in ([1, 2], "text"):
            with self.subTest(doc=doc):
                self.assert_mismatch(parser_file_id(UNLINKED_A), doc, "not a readable JSON object")
        (self.fixes / f"{parser_file_id(UNLINKED_B)}.json").write_text(
            "{not json", encoding="utf-8"
        )
        reasons = [m["reason"] for m in self._merged()["key_mismatches"]]
        self.assertIn("not a readable JSON object", reasons)

    def test_failed_tests_lists_unproven_fixes_only(self) -> None:
        self._write_for(REAL_ID_A, _result(REAL_ID_A, REAL_ID_A, test_result="fail"))
        self._write_for(
            REAL_ID_TRAILING_DASH,
            _result(REAL_ID_TRAILING_DASH, REAL_ID_TRAILING_DASH, test_result="maybe"),
        )
        self._write_for(
            UNLINKED_A, _result(UNLINKED_A, None, action="rejected", test_result="not-run")
        )
        self._write_for(UNLINKED_B, _result(UNLINKED_B, None))
        self.assertEqual(
            self._merged()["failed_tests"],
            [
                {"id": REAL_ID_A, "thread_id": REAL_ID_A, "test_result": "fail"},
                {
                    "id": REAL_ID_TRAILING_DASH,
                    "thread_id": REAL_ID_TRAILING_DASH,
                    "test_result": "not-run",
                },
            ],
        )

    def test_out_of_scope_requests_lifted_and_tagged_with_id(self) -> None:
        self._write_all_valid()
        self._write_for(
            UNLINKED_A, _result(UNLINKED_A, None, out_of_scope_requests=["edit .github/ci.yml"])
        )
        self._write_result("stray", _result("stray", None, out_of_scope_requests=["x"]))
        self.assertEqual(
            self._merged()["out_of_scope_requests"],
            [{"id": UNLINKED_A, "request": "edit .github/ci.yml"}],
        )

    def test_absent_fixes_dir_reports_everything_missing(self) -> None:
        self.fixes.rmdir()
        self.assertEqual(len(self._merged()["missing_results"]), 4)

    def test_index_failing_gate_raises(self) -> None:
        index = self.write("fix-index.json", _index([_entry("a", "same"), _entry("b", "same")]))
        with self.assertRaises(ValueError):
            aggregate_fix_results(index, self.fixes)


class TestAggregateFixResultsHandler(_Aggregate):
    def args(self, index: str) -> argparse.Namespace:
        return argparse.Namespace(
            index=index, fixes_dir=str(self.fixes), out=str(self.root / "fix-results.json")
        )

    def test_writes_aggregate_and_counts(self) -> None:
        self._write_all_valid()
        (self.fixes / f"{parser_file_id(UNLINKED_B)}.json").unlink()
        code, out, err = _call(_cmd_aggregate_fix_results, self.args(self.index))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("expected=4 results=3 missing=1", out)
        self.assertEqual(self.read("fix-results.json")["total_results"], 3)

    def test_bad_index_exits_one_and_writes_nothing(self) -> None:
        index = self.write("bad-index.json", _index([_entry("x", "a$(id)b")]))
        code, out, err = _call(_cmd_aggregate_fix_results, self.args(index))
        self.assertEqual((code, out), (1, ""))
        self.assertNotIn("$(id)", err)
        self.assertFalse((self.root / "fix-results.json").exists())


class TestAggregateFixResultsEndToEnd(_Aggregate):
    def test_real_wrapper(self) -> None:
        self._write_all_valid()
        out = str(self.root / "fix-results.json")
        proc = subprocess.run(  # nosec B603 - fixed argv, no shell, repo-owned binary
            [str(bin_path("workflow")), "aggregate-fix-results", self.index, str(self.fixes), out],
            capture_output=True,
            text=True,
            cwd=str(repo_root()),
            check=False,
            timeout=_WRAPPER_TIMEOUT_S,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read("fix-results.json")["total_results"], 4)
