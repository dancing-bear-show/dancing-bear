"""update-review-concerns promotion rule, sweep counting and the recount gate.

These render the real YAML through the engine, as an agent would receive it,
and execute the rendered jq lines against a fixture workspace. The rereview
stages are shell-heavy and gate the run on exit status, so a read-through is
not enough: the commands have to be shown to pass on good data and fail on
empty or partial data.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404 - runs the workflow's own rendered jq lines in a temp dir
import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.update_review_concerns_prompts_helpers import (
    _ROOT,
    _WORKFLOW,
    _compile,
    _jq_lines,
    _procedure,
    _prompts,
)


class TestPromotionRule(unittest.TestCase):
    """The promotion rule must admit defects no grep can find, and must not
    silently drop a covered class that keeps recurring."""

    def setUp(self) -> None:
        self.prompts = _prompts("/ws", mode="rereview")

    def test_ladder_reason_codes_and_order(self) -> None:
        flat = " ".join(self.prompts["cluster-gaps"].split())
        for code in ("`procedure-not-mechanical`", "`no-sweep`", "`sweep-too-broad`", "`covered`"):
            self.assertIn(code, flat)
        self.assertLess(flat.index("1. pattern"), flat.index("2. structural"))
        self.assertLess(flat.index("2. structural"), flat.index("3. procedure"))
        self.assertIn(
            "Never reject with `no-sweep` or `sweep-too-broad` before attempting a procedure", flat
        )
        self.assertIn(
            "neither a pattern, a structural check, nor a mechanical procedure could be written",
            flat,
        )

    def test_catch_all_and_single_pr_precede_covered(self) -> None:
        text = self.prompts["cluster-gaps"]
        r5 = text[text.index("R5 —") : text.index("R6 —")]
        self.assertLess(r5.index("`catch-all`"), r5.index("`single-pr`"))
        self.assertLess(r5.index("`single-pr`"), r5.index("`covered`"))
        self.assertLess(r5.index("`covered`"), r5.index("the sweep ladder"))

    def test_enforcement_gaps_declared(self) -> None:
        for mode in ("topics", "rereview"):
            _, manifest = _compile(mode=mode)
            self.assertIn(
                "outputs/enforcement-gaps.json",
                manifest.resolved_stages["cluster-gaps"].spec.writes_to,
            )

    def test_every_exit_writes_every_declared_output(self) -> None:
        _, manifest = _compile(mode="rereview")
        declared = [Path(p).name for p in manifest.resolved_stages["cluster-gaps"].spec.writes_to]
        for mode in ("topics", "rereview"):
            flat = " ".join(_prompts("/ws", mode=mode)["cluster-gaps"].split())
            with self.subTest(mode=mode, check="exit rule"):
                start = flat.index("Every exit from this stage, early or not and in either mode")
                rule = flat[start : flat.index("A missing file", start)]
                for name in declared:
                    self.assertIn(name, rule)
            with self.subTest(mode=mode, check="topics path"):
                topics = flat[: flat.index("REREVIEW MODE (only")]
                self.assertIn("write [] to /ws/outputs/enforcement-gaps.json", topics)
            with self.subTest(mode=mode, check="empty-array exits"):
                exits = [
                    m.start()
                    for m in re.finditer(r"write \[\] to gap-clusters\.json", flat, re.IGNORECASE)
                ]
                self.assertEqual(len(exits), 2)  # topics Step 5 and rereview R7
                for at in exits:
                    self.assertIn("enforcement-gaps.json", flat[at : at + 250])
            with self.subTest(mode=mode, check="single-PR rereview"):
                self.assertIn(
                    "Write [] when there are none, which is always the case when pr_number is set",
                    flat,
                )

    def test_every_stage_early_exit_writes_every_declared_output(self) -> None:
        """Beyond cluster-gaps: any paragraph that exits 0 early must still
        write each of its stage's writes_to files, or completion never passes."""
        seen = 0
        for mode in ("topics", "rereview"):
            _, manifest = _compile(mode=mode)
            for name, stage in manifest.resolved_stages.items():
                for para in stage.spec.description.split("\n\n"):
                    if not re.search(r"\bexit 0\b", para, re.IGNORECASE):
                        continue
                    seen += 1
                    for path in stage.spec.writes_to:
                        with self.subTest(mode=mode, stage=name, path=path):
                            self.assertIn(Path(path).name, para)
        self.assertGreaterEqual(seen, 3)  # fetch-review-threads, propose-concerns, update-guides

    def test_propose_concerns_forwards_enforcement_gaps_and_never_proposes_them(self) -> None:
        flat = " ".join(self.prompts["propose-concerns"].split())
        self.assertIn('Copy the "## Enforcement gaps" section', flat)
        self.assertIn("never add one to proposed-concerns.json", flat)
        self.assertLess(flat.index('"## Enforcement gaps"'), flat.index('"## Rejected clusters"'))
        self.assertIn("plus those three sections", flat)

    def test_procedure_entry_format(self) -> None:
        flat = " ".join(self.prompts["propose-concerns"].split())
        self.assertIn('**check** is "Answer yes to each step: "', flat)
        self.assertIn("**triggers** is the procedure trigger verbatim", flat)
        self.assertIn("numbered list", flat)
        self.assertIn('{"procedure"} object', flat)

    def test_lint_kind_is_deferred_to_pr_433(self) -> None:
        self.assertIn("PR #433", _WORKFLOW.read_text(encoding="utf-8"))
        self.assertNotIn('"lint":', self.prompts["cluster-gaps"])


_COUNT_SWEEP_CALL = "./bin/workflow count-sweep --pattern='<pattern>' --path='<path>'"
#: Stages whose text builds a count-sweep command. Asserted equal to the set
#: found by scanning every rendered prompt, so a new caller cannot skip the
#: quoting checks below.
_COUNT_SWEEP_STAGES = {"cluster-gaps", "propose-concerns"}


class TestSweepCounting(unittest.TestCase):
    """Sweeps are counted in-process by count-sweep, never via a spec file and a shell grep."""

    def test_no_stage_prompt_names_the_spec_file_flow(self) -> None:
        for mode in ("topics", "rereview"):
            for name, text in _prompts("/ws", mode=mode).items():
                with self.subTest(mode=mode, stage=name):
                    for banned in ("sweep-spec", "/tmp/", "grep-sweep"):  # nosec B108 - asserted absent, never used as a path
                        self.assertNotIn(banned, text)

    def test_every_stage_building_the_command_is_checked(self) -> None:
        for mode in ("topics", "rereview"):
            with self.subTest(mode=mode):
                found = {
                    name
                    for name, text in _prompts("/ws", mode=mode).items()
                    if "count-sweep --" in text
                }
                self.assertEqual(found, _COUNT_SWEEP_STAGES)

    def test_sweeping_stages_single_quote_the_pattern_and_every_path(self) -> None:
        prompts = _prompts("/ws", mode="rereview")
        for name in sorted(_COUNT_SWEEP_STAGES):
            with self.subTest(stage=name):
                text = prompts[name]
                self.assertIn(_COUNT_SWEEP_CALL, text)
                for leaked in ("wc -l", "Grep tool", "grep -rn", "python3 -I -S -c"):
                    self.assertNotIn(leaked, text)
                calls = re.findall(r"count-sweep --pattern[^\n`]*", text)
                self.assertTrue(calls)
                for call in calls:
                    self.assertTrue(
                        call.startswith("count-sweep --pattern='<pattern>' --path='<path>'"), call
                    )
                    # Every --path in the call, including the repeat form, is quoted.
                    self.assertEqual(re.findall(r"--path(?!=')", call), [], call)
                self.assertNotIn("--path <", text)

    def test_quote_and_newline_refusal_is_in_the_stage_text(self) -> None:
        prompts = _prompts("/ws", mode="rereview")
        for name in sorted(_COUNT_SWEEP_STAGES):
            with self.subTest(stage=name):
                flat = " ".join(prompts[name].split())
                self.assertIn("a pattern containing a single quote or a newline is REFUSED", flat)

    def test_unsafe_path_refusal_precedes_the_command_in_the_stage_text(self) -> None:
        prompts = _prompts("/ws", mode="rereview")
        cluster = " ".join(prompts["cluster-gaps"].split())
        self.assertIn("Check each path against these rules BEFORE writing the command", cluster)
        self.assertIn("is REFUSED, not escaped or quoted around", cluster)
        for char in ("`$`", "a backtick", "`;`", "`|`", "`&`", "a space", "a quote"):
            with self.subTest(char=char):
                self.assertIn(char, cluster)
        propose = " ".join(prompts["propose-concerns"].split())
        self.assertIn("Check every path BEFORE writing the command", propose)
        self.assertIn("is REFUSED, not escaped", propose)

    def test_rendered_call_runs_and_refuses_an_escaping_path(self) -> None:
        text = _prompts("/ws", mode="rereview")["cluster-gaps"]
        self.assertIn(_COUNT_SWEEP_CALL, text)
        argv = [
            str(_ROOT / "bin/workflow"),
            "count-sweep",
            "--pattern=check-params",
            "--path",
            "workflows/",
        ]
        res = subprocess.run(argv, cwd=_ROOT, capture_output=True, text=True, check=False)  # nosec B603 - fixed argv, repo's own wrapper
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertGreater(json.loads(res.stdout)["hits"], 0)
        argv[-1] = "../x"
        res = subprocess.run(argv, cwd=_ROOT, capture_output=True, text=True, check=False)  # nosec B603 - fixed argv, repo's own wrapper
        self.assertEqual((res.returncode, res.stdout), (2, ""))
        self.assertIn("escapes-repo", res.stderr)

    def test_rendered_call_refuses_shell_metacharacter_paths(self) -> None:
        for bad in (
            "src/$(id)",
            "src/`id`",
            "src;id",
            "src|id",
            "src&id",
            "src id",
            "-src",
            "src'x",
        ):
            with self.subTest(path=bad):
                argv = [str(_ROOT / "bin/workflow"), "count-sweep", "--pattern=x", f"--path={bad}"]
                res = subprocess.run(argv, cwd=_ROOT, capture_output=True, text=True, check=False)  # nosec B603 - fixed argv, repo's own wrapper
                self.assertEqual((res.returncode, res.stdout), (2, ""))
                self.assertIn("refused path", res.stderr)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs jq and bash")
class TestReviewRecountGate(unittest.TestCase):
    """The second jq gate verifies each proposal's sweep_hits against its recount file."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        (self.ws / "outputs/sweep-recounts").mkdir(parents=True)
        prompts = _prompts(str(self.ws), mode="rereview")
        jq_lines = _jq_lines(prompts["propose-concerns"])
        (self.gate,) = [c for c in jq_lines if "sweep-recounts/all.json" in c]

    def _write(self, rel: str, doc: object) -> None:
        (self.ws / rel).write_text(json.dumps(doc), encoding="utf-8")

    def _run(self, cmd: str) -> subprocess.CompletedProcess[str]:
        argv = [str(shutil.which("bash")), "-c", cmd]
        return subprocess.run(argv, capture_output=True, text=True, check=False)  # nosec B603 - rendered workflow gate against a temp dir

    def _set_up_happy(self) -> None:
        """Write proposed-concerns.json and all.json for the happy path."""
        proposals = [
            {
                "concern_id": "missing-guard",
                "sweep": {"pattern": "x", "paths": ["src"]},
                "sweep_hits": 3,
                "sweep_hits_reason": None,
            },
            {
                "concern_id": "stale-docs",
                "sweep": {"structural": "every guide mentions the new flag"},
                "sweep_hits": None,
                "sweep_hits_reason": "structural: no pattern to count",
            },
            {
                "concern_id": "proc-concern",
                "sweep": {"procedure": _procedure()},
                "sweep_hits": None,
                "sweep_hits_reason": "procedure: applied per diff, no tree count",
            },
        ]
        self._write("outputs/proposed-concerns.json", proposals)
        self._write("outputs/sweep-recounts/all.json", {"missing-guard": {"hits": 3, "files": 2}})

    def test_happy_path_passes(self) -> None:
        """Matching counts for pattern, null+reason for non-pattern: gate must pass."""
        self._set_up_happy()
        res = self._run(self.gate)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

    def test_fabricated_sweep_hits_fails(self) -> None:
        """A sweep_hits that does not match the recount must fail the gate."""
        proposals = [
            {
                "concern_id": "missing-guard",
                "sweep": {"pattern": "x", "paths": ["src"]},
                "sweep_hits": 99,
                "sweep_hits_reason": None,
            },
        ]
        self._write("outputs/proposed-concerns.json", proposals)
        self._write("outputs/sweep-recounts/all.json", {"missing-guard": {"hits": 3, "files": 2}})
        res = self._run(self.gate)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("missing-guard", res.stdout)
        self.assertIn("99", res.stdout)
        self.assertIn("3", res.stdout)

    def test_pattern_entry_with_null_sweep_hits_fails(self) -> None:
        """A pattern sweep with null sweep_hits must fail — a count is required."""
        proposals = [
            {
                "concern_id": "missing-guard",
                "sweep": {"pattern": "x", "paths": ["src"]},
                "sweep_hits": None,
                "sweep_hits_reason": None,
            },
        ]
        self._write("outputs/proposed-concerns.json", proposals)
        self._write("outputs/sweep-recounts/all.json", {})
        res = self._run(self.gate)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("missing-guard", res.stdout)

    def test_non_pattern_entry_with_integer_sweep_hits_fails(self) -> None:
        """A structural sweep with a numeric sweep_hits must fail."""
        proposals = [
            {
                "concern_id": "stale-docs",
                "sweep": {"structural": "every guide mentions the new flag"},
                "sweep_hits": 5,
                "sweep_hits_reason": "structural: should not have a count",
            },
        ]
        self._write("outputs/proposed-concerns.json", proposals)
        self._write("outputs/sweep-recounts/all.json", {})
        res = self._run(self.gate)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("stale-docs", res.stdout)

    def test_non_pattern_entry_missing_sweep_hits_reason_fails(self) -> None:
        """A non-pattern entry with null sweep_hits_reason must fail."""
        proposals = [
            {
                "concern_id": "proc-concern",
                "sweep": {"procedure": _procedure()},
                "sweep_hits": None,
                "sweep_hits_reason": None,
            },
        ]
        self._write("outputs/proposed-concerns.json", proposals)
        self._write("outputs/sweep-recounts/all.json", {})
        res = self._run(self.gate)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("proc-concern", res.stdout)

    def test_empty_proposals_pass(self) -> None:
        """An empty proposals array trivially passes."""
        self._write("outputs/proposed-concerns.json", [])
        self._write("outputs/sweep-recounts/all.json", {})
        res = self._run(self.gate)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

    def test_gate_is_in_propose_concerns_prompt(self) -> None:
        """The gate is extracted from the rendered prompt (smoke test)."""
        self.assertIn("sweep-recounts/all.json", self.gate)
        self.assertIn("proposed-concerns.json", self.gate)
        self.assertIn("non-negative integer", self.gate)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
