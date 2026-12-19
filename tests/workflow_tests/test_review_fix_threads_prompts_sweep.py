"""review-fix-threads prompts: sweep and resweep shell as rendered.

Four read-through reviews of this workflow missed what one live run found.
These render the real YAML through the engine, as an agent would receive it,
and pin the defects that run exposed in the prose no unit test otherwise
reaches.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - runs git/bash/jq against a temp dir
import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.review_fix_threads_prompts_helpers import (
    _ROOT,
    _WORKFLOW,
    _flat,
    _prompts,
)
from workflow.compiler import compile_workflow
from workflow.dispatch import build_agent_prompt
from workflow.parser import parse_workflow


class TestSweepFixRegressions(unittest.TestCase):
    """Regression sweep stage is present, correctly ordered, and wired properly.

    The nine regression patterns from the 2026-10-06 session (PRs #437/#448/
    #452/#454/#455/#456) are all covered by concerns/fix-regressions.md, which
    the stage selects via --task-type review-fix.
    """

    def setUp(self) -> None:
        self.prompts = _prompts()
        self.stages = list(self.prompts.keys())

    # --- Stage existence and ordering ---

    def test_sweep_pipeline_ordering(self) -> None:
        """fix-aggregate → sweep → refix-dispatch → refix-threads →
        refix-aggregate → resweep → commit-and-push."""
        order = [
            "fix-aggregate",
            "sweep-fix-regressions",
            "refix-dispatch",
            "refix-threads",
            "refix-aggregate",
            "resweep-regressions",
            "commit-and-push",
        ]
        positions = [self.stages.index(name) for name in order]
        self.assertEqual(positions, sorted(positions))

    # --- sweep-fix-regressions: reporter, exits 0 ---

    def test_sweep_prompt_calls_select_concerns_with_review_fix_task_type(self) -> None:
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("--task-type review-fix", prompt)

    def test_sweep_prompt_uses_paths_file_not_inline_paths(self) -> None:
        """Paths passed in shell text split on spaces (CLAUDE.md).
        The stage must use --paths-file."""
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("--paths-file", prompt)

    def test_sweep_is_reporter_exits_zero(self) -> None:
        """sweep-fix-regressions is a reporter — it exits 0 even with blocking
        findings. The gate is resweep-regressions."""
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("Exit 0", prompt)
        self.assertIn("reporter", prompt)

    def test_sweep_prompt_names_unbacked_verification_check(self) -> None:
        """Regression 6: structural check only — test_command must not be executed.
        test_output_tail is NOT in the thread-fixer schema — the check must
        use test_command (a field that exists) instead."""
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertNotIn("test_output_tail", prompt)
        self.assertIn("test_command", prompt)
        # The sweep must not instruct executing test_command (injection risk).
        self.assertNotIn("re-run the\n            test_command", prompt)
        self.assertNotIn("re-run the test_command", prompt)

    def test_sweep_prompt_names_gate_suppressions_check(self) -> None:
        """Regression 7: type: ignore is forbidden by CLAUDE.md."""
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("# type: ignore", prompt)

    def test_sweep_prompt_names_rename_schema_drift_check(self) -> None:
        """Regression 8: renamed field must be updated everywhere."""
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("rename-schema-drift", prompt)

    def test_sweep_prompt_is_read_only_no_edit(self) -> None:
        """The sweep stage must not edit source files."""
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("MUST NOT edit", prompt)

    def test_sweep_prompt_writes_findings_json(self) -> None:
        prompt = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("sweep-findings.json", prompt)

    # --- refix: a real fan-out aggregated by the tested command ---

    def test_refix_threads_is_a_fan_out_over_refix_dispatch(self) -> None:
        """One thread-fixer per refix item, like fix-threads -- not one agent
        for the whole index."""
        stage = next(
            st for st in parse_workflow(str(_WORKFLOW)).stages if st.name == "refix-threads"
        )
        fan_out = stage.fan_out
        if fan_out is None:
            self.fail("refix-threads has no fan_out declaration")
        self.assertEqual(
            (fan_out.source, fan_out.field, fan_out.key), ("refix-dispatch", "items", "index")
        )
        self.assertEqual(stage.agent.role if stage.agent else None, "thread-fixer")

    def test_refix_dispatch_writes_an_empty_index_when_nothing_blocks(self) -> None:
        prompt = _flat(self.prompts["refix-dispatch"])
        self.assertIn('{"total": 0, "items": []}', prompt)
        self.assertIn("blocking_findings", prompt)
        self.assertIn("check-fix-index", prompt)

    def test_refix_dispatch_gates_on_derived_count_not_blocking_field(self) -> None:
        """Gate must derive blocking count from findings[].severity, not the
        agent-written 'blocking' summary field — the two can disagree."""
        prompt = _flat(self.prompts["refix-dispatch"])
        # Must NOT gate on the bare .blocking key alone
        self.assertNotIn('If "blocking" is 0', prompt)
        # Must derive from findings list
        self.assertIn("findings", prompt)
        self.assertIn("severity", prompt)
        # count-blocking CLI replaces the inline python3 one-liner
        self.assertIn("count-blocking", prompt)
        self.assertNotIn("python3 -I -S -c", prompt)

    def test_resweep_gates_on_derived_count_not_blocking_field(self) -> None:
        """resweep-regressions Step 1 must derive blocking count from
        findings[].severity rather than the agent-written 'blocking' field."""
        prompt = _flat(self.prompts["resweep-regressions"])
        self.assertNotIn('If "blocking" is 0', prompt)
        self.assertIn("findings", prompt)
        self.assertIn("severity", prompt)
        # count-blocking CLI replaces the inline python3 one-liner
        self.assertIn("count-blocking", prompt)
        self.assertNotIn("python3 -I -S -c", prompt)

    def test_refix_dispatch_treats_count_mismatch_as_fail_closed(self) -> None:
        """A blocking count that disagrees with the findings list must fail
        closed (use derived count, which is >= reported). The one-liner must
        always print the derived count and always exit 0 — exit 1 on mismatch
        would leave no count to continue with."""
        prompt = _flat(self.prompts["refix-dispatch"])
        self.assertIn("mismatch", prompt)
        # Derived count must be captured (printed), not inferred from exit code
        self.assertIn("printed", prompt)
        # The one-liner must not sys.exit(1) on mismatch
        self.assertNotIn("sys.exit(1)", prompt)

    def test_resweep_treats_count_mismatch_as_fail_closed(self) -> None:
        """resweep: mismatch must fail closed using the derived count. Same
        rule: always print derived, always exit 0."""
        prompt = _flat(self.prompts["resweep-regressions"])
        self.assertIn("mismatch", prompt)
        self.assertIn("printed", prompt)
        self.assertNotIn("sys.exit(1)", prompt)

    def test_refix_results_come_from_aggregate_fix_results(self) -> None:
        """refix-results.json must have fix-results.json's schema, including
        tests_by_result, so the merge and verify-fixes see retry tests."""
        with tempfile.TemporaryDirectory() as ws:
            defn = parse_workflow(str(_WORKFLOW))
            manifest = compile_workflow(
                defn, project_root=_ROOT, trigger_params={"pr_number": "405"}
            )
            prompt = build_agent_prompt(manifest.resolved_stages["refix-aggregate"], defn.name, ws)
            ws = str(Path(ws).resolve())
        self.assertIn(
            f'./bin/workflow aggregate-fix-results "{ws}/outputs/refix-index.json" '
            f'"{ws}/outputs/refixes" "{ws}/outputs/refix-results.json"',
            prompt,
        )

    # --- resweep-regressions: reviewer, the gate ---

    def test_resweep_exit_contract(self) -> None:
        prompt = _flat(self.prompts["resweep-regressions"])
        self.assertIn(
            'still_blocking > 0: set your stage result status to "failed" and exit 1', prompt
        )
        self.assertIn("still_blocking == 0: exit 0", prompt)
        self.assertIn("the check did not run — count it as still blocking", prompt)

    def test_resweep_is_read_only_no_edit(self) -> None:
        """resweep must not edit source files."""
        prompt = _flat(self.prompts["resweep-regressions"])
        self.assertIn("MUST NOT edit", prompt)

    def test_resweep_never_executes_the_stored_probe(self) -> None:
        """The probe is review-thread-driven text in an agent-writable file;
        running it verbatim was a command-injection path."""
        prompt = _flat(self.prompts["resweep-regressions"])
        self.assertIn('it never executes a finding\'s "probe" text', prompt)
        self.assertNotIn("verbatim", prompt)
        sweep = _flat(self.prompts["sweep-fix-regressions"])
        self.assertIn("NO stage executes it", sweep)
        self.assertNotIn("re-runs this command verbatim", sweep)

    def test_a_fixed_claim_never_resolves_a_finding(self) -> None:
        prompt = _flat(self.prompts["resweep-regressions"])
        self.assertIn("is a claim, not evidence — it never resolves a finding", prompt)

    # --- commit-and-push sees refix files ---

    def test_commit_reads_refix_results(self) -> None:
        """commit-and-push must read refix-results.json and include its
        files_changed in the files to stage."""
        prompt = _flat(self.prompts["commit-and-push"])
        self.assertIn("refix-results.json", prompt)

    # --- selection.yaml wiring ---

    def test_selection_yaml_maps_review_fix_task_type_to_fix_regressions_guide(
        self,
    ) -> None:
        """Run the real select-concerns binary; do not string-match the YAML."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("src/foo.py\n")
            paths_file = f.name
        self.addCleanup(Path(paths_file).unlink)

        result = subprocess.run(  # nosec B603 - fixed argv invoking the repo's own CLI
            [
                "./bin/workflow",
                "select-concerns",
                "--paths-file",
                paths_file,
                "--task-type",
                "review-fix",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            cwd=str(_ROOT),
            timeout=60,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"select-concerns failed: {result.stderr}",
        )
        data = json.loads(result.stdout)
        # Output is {"guides": [...]} — the guides key holds the list.
        if isinstance(data, dict):
            raw = data.get("guides") or data.get("selected") or []
            guide_names: list[object] = raw if isinstance(raw, list) else []
        else:
            guide_names = list(data) if data else []
        self.assertIn(
            "fix-regressions.md",
            guide_names,
            f"fix-regressions.md not in selected guides for review-fix: {guide_names}",
        )

    # --- merge-fix-results: behaviour is in test_merge_fix_results.py ---

    def test_merge_fix_results_carries_all_fields(self) -> None:
        """Merged file must carry the fields downstream readers need."""
        prompt_commit = _flat(self.prompts["commit-and-push"])
        # The merge command must appear in commit-and-push
        self.assertIn("merge-fix-results", prompt_commit)
        # The merge must not use python3 -c (which can cause IndentationError)
        self.assertNotIn('python3 -I -S -c "', prompt_commit)
        self.assertNotIn('python3 -c "', prompt_commit)

    def test_downstream_readers_reference_merged_file(self) -> None:
        """verify-fixes, check-prose, plan-resolution, and report must read
        fix-results-merged.json, not fix-results.json, for fields that
        the refix stages may have contributed to."""
        for stage_name in ("verify-fixes", "check-prose", "plan-resolution", "report"):
            with self.subTest(stage=stage_name):
                prompt = _flat(self.prompts[stage_name])
                self.assertIn(
                    "fix-results-merged.json",
                    prompt,
                    f"{stage_name} does not reference fix-results-merged.json",
                )


def _stage_shell_lines(stage: str, workspace: str, starts: tuple[str, ...]) -> str:
    """The shell lines a stage's agent receives, rendered for ``workspace``."""
    defn = parse_workflow(str(_WORKFLOW))
    manifest = compile_workflow(defn, project_root=_ROOT, trigger_params={"pr_number": "405"})
    prompt = build_agent_prompt(manifest.resolved_stages[stage], defn.name, workspace)
    return "\n".join(ln.strip() for ln in prompt.splitlines() if ln.strip().startswith(starts))


_FIX_DIFF = "workflows/code/scripts/fix-diff.sh"
# jq and fix-diff.sh are now separate steps (jq to temp file, then sort)
_DIFF_LINES = ("jq -r '.files_changed[]'", "sort -u ", f"bash {_FIX_DIFF}")
# awk and grep are now separate steps (awk to temp file, then grep the temp file)
_SUPPRESSION_LINE = ("awk '", "grep -nE '")


@unittest.skipUnless(
    all(map(shutil.which, ("git", "jq", "bash", "awk"))), "needs git, jq, bash and awk"
)
class TestSweepShellRunsAsRendered(unittest.TestCase):
    """Run the sweep/resweep shell lines exactly as rendered, in a temp repo.

    PR #463 round 1: ``git diff HEAD`` omitted the fixers' untracked new test
    files, and the suppression grep matched context and deleted lines.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ws, self.repo = root / "ws", root / "repo"
        (self.ws / "outputs").mkdir(parents=True)
        (self.ws / "validation").mkdir()
        self._git("init", "-q", str(self.repo))
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()
        # Pre-existing suppressions: one stays as context, one gets deleted.
        (self.repo / "src/kept.py").write_text("a = 1  # noqa: E501\nb = 2\n")
        (self.repo / "src/gone.py").write_text("x = 1  # type: ignore\ny = 2\n")
        self._git("-C", str(self.repo), "add", "src/kept.py", "src/gone.py")
        self._git("-C", str(self.repo), "commit", "-q", "-m", "base")
        (self.repo / "src/kept.py").write_text("a = 1  # noqa: E501\nb = 3\n")
        (self.repo / "src/gone.py").write_text("y = 2\n")
        self.new_test = self.repo / "tests/test_new.py"
        self.new_test.write_text("def test_x():\n    assert True\n")
        files = ["src/kept.py", "src/gone.py", "tests/test_new.py"]
        (self.ws / "outputs/fix-results.json").write_text(json.dumps({"files_changed": files}))
        (self.ws / "outputs/refix-results.json").write_text(json.dumps({"files_changed": []}))

    @staticmethod
    def _git(*args: str) -> bytes:
        argv = [str(shutil.which("git")), "-c", "user.name=t", "-c", "user.email=t@t", *args]
        return subprocess.run(argv, check=True, capture_output=True, timeout=60).stdout  # nosec B603 - fixed argv, temp repo

    def _bash(self, script: str) -> subprocess.CompletedProcess[str]:
        argv = [str(shutil.which("bash")), "-c", script]
        return subprocess.run(
            argv,
            cwd=self.repo,
            capture_output=True,
            text=True,  # nosec B603 - runs the workflow's own rendered lines in a temp repo
            timeout=60,
            check=False,
        )

    def _patch(self, stage: str, name: str) -> str:
        script = _stage_shell_lines(stage, str(self.ws), _DIFF_LINES)
        self.assertEqual(script.count(_FIX_DIFF), 1)
        # The temp repo is the cwd, so point the rendered line at this checkout's script.
        res = self._bash(script.replace(_FIX_DIFF, str(_ROOT / _FIX_DIFF)))
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        return (self.ws / "validation" / name).read_text()

    def test_sweep_diff_includes_untracked_files_without_staging(self) -> None:
        patch = self._patch("sweep-fix-regressions", "sweep-diff.patch")
        for path in ("src/kept.py", "src/gone.py", "tests/test_new.py"):
            with self.subTest(path=path):
                self.assertIn(f"b/{path}", patch)
        self.assertIn("+def test_x():", patch)
        self.assertEqual(self._git("-C", str(self.repo), "diff", "--cached", "--name-only"), b"")
        self.assertIn(b"?? tests/", self._git("-C", str(self.repo), "status", "--porcelain"))

    def test_fix_diff_fails_on_a_path_that_does_not_exist(self) -> None:
        paths = self.ws / "validation/paths.txt"
        for listed, expected_ok in (("src/kept.py\n", True), ("src/kept.py\nsrc/nope.py\n", False)):
            with self.subTest(listed=listed):
                paths.write_text(listed)
                res = self._bash(f'bash "{_ROOT / _FIX_DIFF}" "{paths}"')
                self.assertEqual(res.returncode == 0, expected_ok, res.stderr)

    def _suppressions(self) -> subprocess.CompletedProcess[str]:
        self._patch("resweep-regressions", "resweep-diff.patch")
        script = _stage_shell_lines("resweep-regressions", str(self.ws), _SUPPRESSION_LINE)
        return self._bash(script)

    def test_context_and_deleted_suppressions_are_not_reported(self) -> None:
        res = self._suppressions()
        self.assertEqual((res.returncode, res.stdout), (1, ""))

    def test_an_added_suppression_in_an_untracked_file_is_reported(self) -> None:
        self.new_test.write_text(
            "import unittest\n@unittest.skip('later')\ndef test_x():\n    pass\n"
        )
        res = self._suppressions()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(len(res.stdout.splitlines()), 1)
        self.assertIn("@unittest.skip('later')", res.stdout)

    def test_an_added_suppression_in_a_tracked_file_is_reported(self) -> None:
        (self.repo / "src/kept.py").write_text("a = 1  # noqa: E501\nb = 3  # type: ignore\n")
        res = self._suppressions()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.count("# type: ignore"), 1)
        self.assertNotIn("E501", res.stdout)


@unittest.skipUnless(
    all(map(shutil.which, ("git", "jq", "bash", "awk"))), "needs git, jq, bash and awk"
)
class TestResweepSuppressionAlwaysRuns(TestSweepShellRunsAsRendered):
    """Suppression scan must run even when derived blocking count is 0.

    PR #463 thread ~1574: the old fast-path on blocking=0 skipped Steps 2-4
    entirely, meaning the deterministic suppression check never ran when the
    sweep reviewer found nothing blocking.  A `# type: ignore` added by a
    fixer would then be invisible to the stage.
    """

    def _sweep_findings_with_blocking(self, blocking: int) -> str:
        """Write a sweep-findings.json with the given blocking count and return its path."""
        findings = [{"severity": "critical"}] * blocking
        doc = {"total": blocking, "blocking": blocking, "findings": findings}
        path = str(self.ws / "validation" / "sweep-findings.json")
        (self.ws / "validation").mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(doc))
        return path

    def test_prompt_does_not_exit_early_on_zero_blocking(self) -> None:
        """The resweep prompt must not say 'exit 0' immediately after blocking=0."""
        prompt = _flat(_prompts()["resweep-regressions"])
        # The old fast-path text described writing resweep.json and exiting
        # immediately on 0.  The corrected version must only skip if no files changed.
        lines = prompt.splitlines()
        zero_exit_idx = next(
            (i for i, ln in enumerate(lines) if 'still_blocking": 0' in ln and "exit 0" in ln), None
        )
        # Any early-exit sentence on zero blocking must be conditional on
        # files_changed also being empty, not on the derived count alone.
        if zero_exit_idx is not None:
            context = " ".join(lines[max(0, zero_exit_idx - 3) : zero_exit_idx + 3])
            self.assertIn(
                "files_changed",
                context,
                "An early exit on zero blocking must be gated on files_changed "
                "also being empty — otherwise the suppression scan is skipped",
            )

    def test_jq_failure_fails_stage_not_counted_as_zero(self) -> None:
        """When jq fails building the paths list the stage must fail outright.
        The old 'count every blocking finding as still blocking' fallback yields
        still_blocking=0 when derived=0, making the stage appear to pass."""
        prompt = _flat(_prompts()["resweep-regressions"])
        # The prompt must say FAIL THE STAGE (or equivalent) on jq/fix-diff failure,
        # not "count every blocking finding" which silently passes at derived=0.
        self.assertIn(
            "FAIL THE STAGE",
            prompt,
            "resweep must instruct failing the stage outright on jq/fix-diff "
            "failure — 'count every blocking finding as still blocking' is wrong "
            "when derived=0 because it yields still_blocking=0 and passes",
        )
        # The old fallback text must not appear (it silently passes at derived=0).
        self.assertNotIn(
            "count every blocking finding as still blocking",
            prompt,
            "fallback 'count every blocking finding' must be removed — it passes "
            "silently when derived=0",
        )

    @unittest.skipUnless(
        all(map(shutil.which, ("git", "jq", "bash", "awk"))), "needs git, jq, bash and awk"
    )
    def test_suppression_detected_when_blocking_is_zero(self) -> None:
        """When sweep found 0 blocking findings but a fixer added # type: ignore,
        the suppression scan must still run and report it as still-blocking."""
        # The sweep found nothing blocking.
        self._sweep_findings_with_blocking(0)
        # The fixer added a # type: ignore in a tracked file.
        (self.repo / "src/kept.py").write_text("a = 1  # noqa: E501\nb = 3  # type: ignore\n")
        # Build the resweep diff (Step 2).
        patch_content = self._patch("resweep-regressions", "resweep-diff.patch")
        self.assertIn("# type: ignore", patch_content, "diff must contain the added type: ignore")
        # Run the suppression grep (Step 3).
        script = _stage_shell_lines("resweep-regressions", str(self.ws), _SUPPRESSION_LINE)
        res = self._bash(script)
        self.assertEqual(
            res.returncode,
            0,
            f"suppression grep must exit 0 (hit) even when blocking=0; stderr={res.stderr!r}",
        )
        self.assertIn("# type: ignore", res.stdout)


@unittest.skipUnless(all(map(shutil.which, ("grep",))), "needs grep")
class TestSuppressionRegexAnchoring(unittest.TestCase):
    """@unittest.skip and @pytest.mark.skip must be anchored so that
    skipIf/skipUnless/skipif (conditional, reason-bearing variants) are not
    matched by the gate-suppressions grep."""

    # The suppression grep pattern extracted from the rendered prompt.
    _PATTERN = (
        r"# type: ignore|# noqa|# nosec|# NOSONAR"
        r"|@unittest\.skip(\(|$|[[:space:]])"
        r"|@pytest\.mark\.skip(\(|$|[[:space:]])"
        r"|@unittest\.expectedFailure"
    )

    def _grep(self, line: str) -> bool:
        """Return True if the ERE pattern matches ``line``."""
        res = subprocess.run(  # nosec B603 - fixed argv, grep ERE, no shell
            [str(shutil.which("grep")), "-qE", self._PATTERN],
            input=line,
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        return res.returncode == 0

    # --- must NOT match ---
    def test_skipIf_not_matched(self) -> None:
        self.assertFalse(self._grep("@unittest.skipIf(condition, 'reason')"))

    def test_skipUnless_not_matched(self) -> None:
        self.assertFalse(self._grep("@unittest.skipUnless(cond, 'reason')"))

    def test_pytest_skipif_not_matched(self) -> None:
        self.assertFalse(self._grep("@pytest.mark.skipif(sys.version_info < (3,), reason='old')"))

    # --- must match ---
    def test_bare_unittest_skip_matched(self) -> None:
        self.assertTrue(self._grep("@unittest.skip"))

    def test_unittest_skip_with_paren_matched(self) -> None:
        self.assertTrue(self._grep("@unittest.skip('not yet implemented')"))

    def test_bare_pytest_mark_skip_matched(self) -> None:
        self.assertTrue(self._grep("@pytest.mark.skip"))

    def test_pytest_mark_skip_with_paren_matched(self) -> None:
        self.assertTrue(self._grep("@pytest.mark.skip(reason='slow')"))

    def test_type_ignore_still_matched(self) -> None:
        self.assertTrue(self._grep("x = 1  # type: ignore"))

    def test_expected_failure_still_matched(self) -> None:
        self.assertTrue(self._grep("@unittest.expectedFailure"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
