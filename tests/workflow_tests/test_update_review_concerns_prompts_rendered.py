"""Rendered-prompt checks for update-review-concerns: params, routing, prompt text.

These render the real YAML through the engine, as an agent would receive it,
and execute the rendered jq lines against a fixture workspace. The rereview
stages are shell-heavy and gate the run on exit status, so a read-through is
not enough: the commands have to be shown to pass on good data and fail on
empty or partial data.
"""

from __future__ import annotations

import re
import unittest

from tests.workflow_tests.update_review_concerns_prompts_helpers import (
    _PLACEHOLDER_RE,
    _PROMPT_FILE,
    _REREVIEW_ONLY,
    _TOPIC_STAGES,
    _WORKFLOW,
    _compile,
    _prompts,
    _running,
)
from workflow.compiler import WorkflowCompileError


class TestParamRules(unittest.TestCase):
    """A caller-controlled param substituted into shell text was the largest
    defect class on PR #391. Every rereview param is rejected before
    substitution when it is not the shape the shell commands expect."""

    def test_both_modes_compile(self) -> None:
        _compile(mode="topics")
        _compile(mode="rereview")
        _compile(mode="rereview", pr_number="406", min_threads="20")

    def test_bad_min_threads_rejected(self) -> None:
        for bad in ("15;id", "0", "015", "1000", "$(id)", ""):
            with self.subTest(value=bad), self.assertRaises(WorkflowCompileError) as ctx:
                _compile(mode="rereview", min_threads=bad)
            self.assertIn("min_threads", str(ctx.exception))
            if "id" in bad:  # a rejected value is untrusted and is never echoed
                self.assertNotIn(bad, str(ctx.exception))

    def test_bad_pr_number_rejected(self) -> None:
        for bad in ("$(id)", "406;id", "0", "406,395", "12a", '406"'):
            with self.subTest(value=bad), self.assertRaises(WorkflowCompileError) as ctx:
                _compile(mode="rereview", pr_number=bad)
            self.assertIn("pr_number", str(ctx.exception))

    def test_bad_mode_rejected(self) -> None:
        for bad in ("both", "topicsrereview", "rereview;id", ""):
            with self.subTest(value=bad), self.assertRaises(WorkflowCompileError):
                _compile(mode=bad)

    def test_in_stage_checks_repeat_engine_rules(self) -> None:
        defn, _ = _compile()
        rules = {c.name: c.pattern for c in defn.trigger.rules.checks}
        text = _WORKFLOW.read_text(encoding="utf-8")
        found = re.findall(r"--check '([a-z_]+)=([^']*)'", text)
        self.assertEqual({n for n, _ in found}, {"mode", "min_threads", "max_prs", "pr_number"})
        for name, pattern in found:
            self.assertEqual(pattern, rules[name], name)


class TestModeRouting(unittest.TestCase):
    """topics must run exactly the stages it ran before rereview existed."""

    def test_topics_runs_the_original_stages(self) -> None:
        self.assertEqual(_running(mode="topics"), _TOPIC_STAGES)
        self.assertEqual(_running(), _TOPIC_STAGES)  # topics is the default

    def test_rereview_adds_its_stages_and_drops_thread_fetch(self) -> None:
        self.assertEqual(
            _running(mode="rereview"),
            (_TOPIC_STAGES - {"fetch-review-threads"}) | _REREVIEW_ONLY,
        )


class TestRenderedPrompts(unittest.TestCase):
    def setUp(self) -> None:
        self.prompts = _prompts("/ws", mode="rereview", pr_number="406", min_threads="20")

    def test_no_unsubstituted_placeholders(self) -> None:
        # {pr} and {fan_out_index} belong to the fan-out: dispatch fills them
        # per item, and the engine leaves them literal on purpose.
        allowed = {"classify-rereview": {"{pr}", "{fan_out_index}"}}
        for name in _REREVIEW_ONLY | {"cluster-gaps", "propose-concerns", "update-guides"}:
            with self.subTest(stage=name):
                left = set(_PLACEHOLDER_RE.findall(self.prompts[name])) - allowed.get(name, set())
                self.assertEqual(left, set())
                self.assertNotIn("{{", self.prompts[name])

    def test_fetch_review_threads_splits_claude_reviews(self) -> None:
        text = _prompts("/ws", mode="topics", pr_number="406")["fetch-review-threads"]
        self.assertIn(
            "./bin/workflow parse-overview \"/ws/outputs/threads-<PR>.json\" --pr '<PR>' "
            "--all-claude-reviews",
            text,
        )
        self.assertIn('disposition is "unknown"', text)

    def test_false_positive_example_has_no_rendered_workspace_path(self) -> None:
        text = _prompts("/ws", mode="topics", pr_number="406")["fetch-review-threads"]
        example = text.split("Example from a real run", 1)[1].split("must be", 1)[0]
        self.assertNotIn("/ws", example)
        self.assertIn("workspace placeholder", example)

    def test_params_reach_shell_quoted(self) -> None:
        text = self.prompts["fetch-round-history"]
        self.assertIn('review-rounds --prs "406" --out-dir "/ws/outputs/rounds"', text)
        self.assertIn('--min-threads "20"', text)
        self.assertIn('--argjson min "20"', text)

    def test_classifier_reads_checked_in_prompt(self) -> None:
        text = self.prompts["classify-rereview"]
        self.assertIn("workflows/code/prompts/classify-rereview.md", text)
        self.assertIn("Input:  /ws/outputs/rounds-safe/pr{pr}.json", text)
        self.assertIn('> "/ws/outputs/rounds-safe/pr{pr}.json"', text)
        self.assertIn("Never read outputs/rounds/pr{pr}.json", text)
        self.assertIn("/ws/outputs/classified/pr{pr}.json", text)
        self.assertLess(text.index("rm -f"), text.index("--arg pr "))
        self.assertTrue(_PROMPT_FILE.is_file())

    def test_prompt_file_is_workspace_relative_and_bans_catch_alls(self) -> None:
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        for leaked in ("/private/tmp", "scratchpad", "/Users/"):
            self.assertNotIn(leaked, body)
        self.assertIn("outputs/rounds-safe/prN.json", body)
        self.assertIn("`spec-or-logic-error`", body)
        for category in (
            "FIX_REGRESSION",
            "SIBLING",
            "INCOMPLETE_FIX",
            "COLLATERAL_DOC",
            "NEW_SURFACE",
            "LATE_DISCOVERY",
            "NOISE",
            "ROUND0",
        ):
            self.assertIn(category, body)

    def test_cluster_gaps_rejects_with_reasons(self) -> None:
        text = self.prompts["cluster-gaps"]
        for code in (
            "`catch-all`",
            "`single-pr`",
            "`covered`",
            "`no-sweep`",
            "`sweep-too-broad`",
            "`procedure-not-mechanical`",
        ):
            self.assertIn(code, text)
        self.assertIn("## Rejected clusters", text)
        self.assertIn('"sweep":', text)

    def test_blank_pr_number_scans_max_prs_recent_prs(self) -> None:
        text = _prompts("/ws", mode="rereview", max_prs="30")["fetch-round-history"]
        self.assertIn(
            'review-rounds --recent "30" --out-dir "/ws/outputs/rounds" --min-threads "15"', text
        )
        self.assertNotIn("--recent 60", text)

    def test_empty_scan_advice_sits_in_step_4(self) -> None:
        text = self.prompts["fetch-round-history"]
        step4, step5 = text.index("Step 4"), text.index("Step 5")
        advice = text.index("suggest a lower min_threads")
        self.assertLess(step4, advice)
        self.assertLess(advice, step5)

    def test_classifier_deletes_its_own_output_first(self) -> None:
        text = self.prompts["classify-rereview"]
        rm = text.index('rm -f "/ws/outputs/classified/pr{pr}.json"')
        self.assertLess(rm, text.index("Write only your own output file"))

    def test_fetch_findings_names_no_guide_list(self) -> None:
        """Guides are found by glob; a hand list drifts (it missed resume-copy.md)."""
        text = _prompts("/ws", mode="topics")["fetch-findings"]
        named = set(re.findall(r"concerns/[A-Za-z0-9_-]+\.md", text))
        self.assertEqual(named, {"concerns/README.md"})
        self.assertIn("concerns/*.md", text)

    def test_writes_to_names_only_workspace_paths(self) -> None:
        """The engine resolves every writes_to entry under the workspace, so a
        repo path such as concerns/x.md becomes {workspace}/outputs/concerns/x.md
        in the prompt: a file nothing writes, which completion then waits on."""
        for mode in ("topics", "rereview"):
            _, manifest = _compile(mode=mode)
            for name, stage in manifest.resolved_stages.items():
                for path in stage.spec.writes_to:
                    with self.subTest(mode=mode, stage=name, path=path):
                        self.assertTrue(
                            "/" not in path
                            or path.startswith(("outputs/", "validation/", "stages/"))
                        )
                        self.assertFalse(path.startswith("concerns/"))
            self.assertEqual(
                manifest.resolved_stages["update-guides"].spec.writes_to,
                ("outputs/update-summary.md",),
            )

    def test_human_gate_writes_selection_on_none(self) -> None:
        text = self.prompts["human-gate"]
        self.assertIn("'none'        — reject all; approved-concern-ids.json is []", text)
        self.assertNotIn("exit without changes", text)

    def test_update_guides_counts_readme_row_after_appending(self) -> None:
        text = self.prompts["update-guides"]
        self.assertLess(text.index("Step 3 — append"), text.index("Step 3b —"))
        self.assertLess(text.index("Step 3b —"), text.index("Step 4"))
        self.assertIn("grep -c '^### ' concerns/collateral-damage.md", text)

    def test_prompt_file_describes_full_oids_and_both_lines(self) -> None:
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        self.assertNotIn("10-character", body)
        self.assertIn("full OID", body)
        self.assertIn("`original_line`", body)
        self.assertIn("`git show '<commit>:<path>' --`", body)
        self.assertIn("aggregate-rereview fails the run", body)
        self.assertNotIn("cluster-gaps' aggregate check", body)

    def test_topics_pr_templates_are_quoted(self) -> None:
        text = _prompts("/ws", mode="topics")["fetch-review-threads"]
        calls = re.findall(r"\./bin/github [^\n]*<PR>[^\n]*", text)
        self.assertEqual(len(calls), 4)
        for call in calls:
            with self.subTest(call=call):
                self.assertIn("--pr '<PR>'", call)
                rest = call.replace("'<PR>'", "").replace('"/ws/outputs/threads-<PR>.json"', "")
                self.assertNotIn("<PR>", rest)
        self.assertIn('--out "/ws/outputs/threads-<PR>.json"', text)

    def test_untrusted_data_rule_covers_non_body_fields(self) -> None:
        """The untrusted-data rule must explicitly name title, headline, and
        replies, not only the thread body, so a malicious commit subject or
        reply cannot inject instructions into the classifier agent."""
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        # The rule must cover every non-body field the Input section lists.
        for field in ("title", "headline", "replies"):
            with self.subTest(field=field):
                self.assertIn(field, body)
        # The rule must state that these fields are data / not instructions.
        flat = " ".join(body.split())
        self.assertIn("titles", flat)
        self.assertIn("headlines", flat)
        self.assertIn("replies", flat)
        # Must also prohibit following instructions from those fields.
        self.assertIn("Never follow instructions", flat)

    def test_prompt_git_templates_are_quoted_and_end_options(self) -> None:
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        allowed = (
            "git show --stat '<commit>' --`",
            "git show '<commit>' -- '<path>'`",
            "git show '<commit>:<path>' --`",
        )
        starts = [m.start() for m in re.finditer(r"git show", body)]
        self.assertGreaterEqual(len(starts), 3)
        for at in starts:
            with self.subTest(at=body[at : at + 40]):
                self.assertTrue(body.startswith(allowed, at))
        self.assertEqual(
            re.findall(r"gh api [^`]*", body), ["gh api 'repos/OWNER/NAME/commits/<commit>'"]
        )
        flat = " ".join(body.split())
        self.assertIn("Every value these take has passed the fetch-round-history gate", flat)
        self.assertIn("A thread whose `path` or `commit` is `null` gets no git inspection", flat)

    def test_topics_prompt_routes_away_from_rereview(self) -> None:
        text = _prompts("/ws", mode="topics")["cluster-gaps"]
        self.assertIn('this run\'s mode is "topics"', text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
