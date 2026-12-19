"""Tests for workflow.dispatch — agent prompt building and dispatch instructions."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.helpers.factories import (
    make_agent_spec,
    make_domain_rule,
    make_resolved_stage,
    make_stage_spec,
    make_validation_spec,
)
from workflow.dispatch import (
    KNOWN_ROLES,
    WORKSPACE_ROOT_PREFIXES,
    build_agent_prompt,
    build_dispatch_instruction,
    build_group_dispatch,
    writes_to_relpath,
)
from workflow.dispatchers import LocalDispatcher
from workflow.models import StageKind

# ---------------------------------------------------------------------------
# KNOWN_ROLES completeness
# ---------------------------------------------------------------------------

_EXPECTED_ROLES = {
    "researcher",
    "code-writer",
    "doc-writer",
    "reviewer",
    "tester",
    "ci-fixer",
    "fact-checker",
}


class TestKnownRoles(unittest.TestCase):
    def test_all_expected_roles_present(self) -> None:
        for role in _EXPECTED_ROLES:
            with self.subTest(role=role):
                self.assertIn(role, KNOWN_ROLES)

    def test_all_values_are_strings(self) -> None:
        for role in KNOWN_ROLES:
            with self.subTest(role=role):
                self.assertIsInstance(role, str)

    def test_minimum_seven_roles(self) -> None:
        self.assertGreaterEqual(len(KNOWN_ROLES), 7)

    def test_every_defined_agent_is_a_known_role(self) -> None:
        """Each .claude/agents/<name>.md must appear in KNOWN_ROLES.

        A role missing here still dispatches — build_dispatch_instruction only
        logs a warning — so the gap is invisible on an unattended run. This
        test is what makes adding an agent definition without registering it a
        red build instead of a log line nobody reads.
        """
        agents_dir = Path(__file__).resolve().parents[2] / ".claude" / "agents"
        defined = {p.stem for p in agents_dir.glob("*.md")}
        self.assertTrue(defined, f"no agent definitions found under {agents_dir}")
        missing = sorted(defined - set(KNOWN_ROLES))
        self.assertEqual(
            missing,
            [],
            f"agent definitions absent from KNOWN_ROLES: {missing}",
        )

    def test_every_known_role_has_a_workflow_skill_role_map_row(self) -> None:
        """Each KNOWN_ROLES entry must have a row in the /workflow ROLE_MAP table.

        The orchestrator spawns agents via ``ROLE_MAP[role]`` from
        .claude/skills/workflow/SKILL.md, so a role registered here but absent
        from that table dies with KeyError at spawn, before the stage writes
        any output.
        """
        skill = Path(__file__).resolve().parents[2] / ".claude" / "skills" / "workflow" / "SKILL.md"
        text = skill.read_text()
        header = "| Agent Role | subagent_type |"
        self.assertIn(header, text, f"ROLE_MAP table header not found in {skill}")
        # Only the contiguous table under the header: other two-column tables
        # in SKILL.md must not satisfy this check.
        table = []
        for line in text.split(header, 1)[1].splitlines()[1:]:
            if not line.startswith("|"):
                break
            table.append(line)
        rows = re.findall(r"^\| `([^`]+)` \| `([^`]+)` \|$", "\n".join(table), re.MULTILINE)
        mapped = {role for role, _ in rows}
        self.assertTrue(mapped, f"no ROLE_MAP rows parsed from {skill}")
        missing = sorted(set(KNOWN_ROLES) - mapped)
        self.assertEqual(missing, [], f"KNOWN_ROLES absent from ROLE_MAP in {skill}: {missing}")

    def test_unknown_role_still_dispatches_with_warning(self) -> None:
        """An unregistered role must warn but still pass through as agent_type.

        The sad path to the test above: dispatch must not raise or silently
        rewrite the role, or a typo would fail in a way that is harder to
        diagnose than the warning.
        """
        stage = make_resolved_stage(
            spec=make_stage_spec(
                name="bogus-stage",
                kind=StageKind.gather,
                agent=make_agent_spec(role="definitely-not-a-role"),
            )
        )
        with tempfile.TemporaryDirectory() as workspace:
            with self.assertLogs("workflow.dispatch", level="WARNING") as captured:
                instruction = build_dispatch_instruction(stage, "test-workflow", workspace)
        self.assertEqual(instruction["agent_type"], "definitely-not-a-role")
        self.assertTrue(
            any("definitely-not-a-role" in line for line in captured.output),
            f"expected a warning naming the role, got {captured.output}",
        )


# ---------------------------------------------------------------------------
# build_agent_prompt — gather stage
# ---------------------------------------------------------------------------


class TestBuildAgentPromptIsolation(unittest.TestCase):
    """An isolated agent's prompt must not point at the shared workspace.

    It cannot write there, and the orchestrator waits on files that would
    never appear — the stage deadlocks instead of failing.
    """

    def _prompt(self, isolation: str | None) -> str:
        from workflow.models import AgentSpec

        spec = make_stage_spec(
            name="iso",
            agent=AgentSpec(role="code-writer", isolation=isolation),
            writes_to=("outputs/report.json",),
        )
        return build_agent_prompt(make_resolved_stage(spec=spec, index=1), "wf", "/ws")

    def test_isolated_prompt_has_no_workspace_paths(self) -> None:
        prompt = self._prompt("worktree")
        self.assertNotIn("/ws/", prompt)
        self.assertIn("<your-cwd>", prompt)

    def test_isolated_prompt_explains_copy_back(self) -> None:
        prompt = self._prompt("worktree")
        self.assertIn("OWN git worktree", prompt)
        self.assertIn("copies your outputs/", prompt)

    def test_non_isolated_prompt_still_uses_workspace(self) -> None:
        prompt = self._prompt(None)
        self.assertIn("/ws/outputs/report.json", prompt)
        self.assertNotIn("<your-cwd>", prompt)

    def test_isolated_validate_fallback_stays_in_worktree(self) -> None:
        """A validate stage with no writes_to must not fall back to {ws}.

        The no-writes_to branch emitted shared validation/ paths regardless of
        isolation, so the parent waited on files outside the agent's worktree.
        """
        from workflow.models import AgentSpec, StageKind, ValidationSpec, ValidationStrategy

        spec = make_stage_spec(
            name="iso-val",
            kind=StageKind.validate,
            agent=AgentSpec(role="reviewer", isolation="worktree"),
            validation=ValidationSpec(strategy=ValidationStrategy.unit, criteria=("check it",)),
        )
        prompt = build_agent_prompt(make_resolved_stage(spec=spec, index=2), "wf", "/ws")
        self.assertIn("<your-cwd>/validation/iso-val-findings.json", prompt)
        self.assertNotIn("/ws/validation/", prompt)

    def _prompt_with_inputs(self, isolation: str | None) -> str:
        """An execute stage that both reads upstream and writes output."""
        from workflow.models import AgentSpec, StageKind

        spec = make_stage_spec(
            name="iso",
            kind=StageKind.execute,
            agent=AgentSpec(role="code-writer", isolation=isolation),
            reads_from=("upstream",),
            writes_to=("outputs/report.json",),
        )
        return build_agent_prompt(make_resolved_stage(spec=spec, index=1), "wf", "/ws")

    def test_isolated_inputs_come_from_own_cwd(self) -> None:
        """The boundary applies to reads too, not only writes.

        An isolated agent cannot read the shared workspace either; pointing it
        at {ws} makes it read outside its worktree or find nothing.
        """
        prompt = self._prompt_with_inputs("worktree")
        self.assertIn("<your-cwd>/inputs/", prompt)
        self.assertIn("upstream", prompt)
        self.assertNotIn("/ws/", prompt)

    def test_isolated_inputs_do_not_name_a_synthetic_file(self) -> None:
        """Never name one <dep>.json per dependency.

        A stage may declare several outputs of different types (design.md AND
        design.json). Naming a single synthetic file points the agent at
        something that does not exist and silently drops the rest.
        """
        prompt = self._prompt_with_inputs("worktree")
        self.assertNotIn("inputs/upstream.json", prompt)
        self.assertIn("same relative path", prompt)

    def test_non_isolated_inputs_still_come_from_workspace(self) -> None:
        prompt = self._prompt_with_inputs(None)
        self.assertIn("/ws/stages/*-upstream.json", prompt)
        self.assertNotIn("<your-cwd>", prompt)


class TestBuildAgentPromptGather(unittest.TestCase):
    def test_contains_stage_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(
                name="gather-filters",
                kind=StageKind.gather,
                agent=make_agent_spec(role="researcher"),
            )
            resolved = make_resolved_stage(
                spec=stage,
                cli_commands=("./bin/mail-assistant filters list -- --format json",),
            )
            prompt = build_agent_prompt(resolved, "my-workflow", tmp_dir)
            self.assertIn("gather-filters", prompt)

    def test_contains_cli_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cmd = "./bin/mail-assistant filters list -- --format json"
            stage = make_stage_spec(name="gather-filters", kind=StageKind.gather)
            resolved = make_resolved_stage(spec=stage, cli_commands=(cmd,))
            prompt = build_agent_prompt(resolved, "my-workflow", tmp_dir)
            self.assertIn(cmd, prompt)

    def test_contains_workspace_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(name="gather-data", kind=StageKind.gather)
            resolved = make_resolved_stage(spec=stage)
            prompt = build_agent_prompt(resolved, "my-workflow", tmp_dir)
            self.assertIn(tmp_dir, prompt)

    def test_contains_output_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(
                name="gather-data",
                kind=StageKind.gather,
                writes_to=("filters.json", "labels.json"),
            )
            resolved = make_resolved_stage(spec=stage)
            prompt = build_agent_prompt(resolved, "my-workflow", tmp_dir)
            self.assertIn("filters.json", prompt)
            self.assertIn("labels.json", prompt)


# ---------------------------------------------------------------------------
# build_agent_prompt — validate stage
# ---------------------------------------------------------------------------


class TestBuildAgentPromptValidate(unittest.TestCase):
    def test_contains_domain_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            rule = make_domain_rule(id="DR-001", description="Accuracy must be > 0.9")
            validation = make_validation_spec(
                strategy="unit",
                domain_rules=(rule,),
            )
            stage = make_stage_spec(
                name="validate-filters",
                kind=StageKind.validate,
                validation=validation,
            )
            resolved = make_resolved_stage(spec=stage)
            prompt = build_agent_prompt(resolved, "my-workflow", tmp_dir)
            self.assertTrue("DR-001" in prompt or "Accuracy" in prompt)

    def test_contains_strategy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            validation = make_validation_spec(strategy="cross_unit")
            stage = make_stage_spec(
                name="cross-validate",
                kind=StageKind.validate,
                validation=validation,
            )
            resolved = make_resolved_stage(spec=stage)
            prompt = build_agent_prompt(resolved, "my-workflow", tmp_dir)
            self.assertTrue("cross_unit" in prompt or "cross" in prompt)

    def _validate_prompt(self, description: str) -> str:
        stage = make_stage_spec(
            name="scan-x",
            kind=StageKind.validate,
            description=description,
            validation=make_validation_spec(strategy="unit", criteria=("c1",)),
        )
        return build_agent_prompt(make_resolved_stage(spec=stage), "wf", "/ws")

    def test_prompt_contains_description_with_workspace_resolved(self) -> None:
        prompt = self._validate_prompt("Scan for widgets under {workspace}/analysis.")
        self.assertIn("## Task", prompt)
        self.assertIn("Scan for widgets under /ws/analysis.", prompt)
        self.assertNotIn("{workspace}", prompt)

    def test_description_declares_precedence_over_generic_findings_array(self) -> None:
        prompt = self._validate_prompt('Write {"critical": [], "minor": []}')
        self.assertIn("follow the Task schema exactly", prompt)
        self.assertLess(prompt.index("## Task"), prompt.index("## Findings Format"))

    def test_empty_description_omits_task_section(self) -> None:
        prompt = self._validate_prompt("")
        self.assertNotIn("## Task", prompt)
        self.assertIn("## Criteria", prompt)

    def _validate_fan_out_prompt(self, description: str) -> str:
        from workflow.models import FanOutSpec

        stage = make_stage_spec(
            name="scan-x",
            kind=StageKind.validate,
            description=description,
            validation=make_validation_spec(strategy="unit", criteria=("c1",)),
            fan_out=FanOutSpec(source="dispatch", field="items", key="index"),
        )
        return build_agent_prompt(make_resolved_stage(spec=stage, index=4), "wf", "/ws")

    def test_fan_out_note_follows_the_task(self) -> None:
        prompt = self._validate_fan_out_prompt("Check group {index}.")
        self.assertIn("Check group {index}.", prompt)
        self.assertLess(prompt.index("## Task"), prompt.index("## Fan-out"))
        self.assertIn("/stages/004-scan-x-{fan_out_index}.json", prompt)

    def test_fan_out_note_renders_without_a_description(self) -> None:
        """The per-item result path needs the note even when there is no Task."""
        prompt = self._validate_fan_out_prompt("")
        self.assertNotIn("## Task", prompt)
        self.assertEqual(prompt.count("## Fan-out"), 1)
        self.assertIn("/stages/004-scan-x-{fan_out_index}.json", prompt)


# ---------------------------------------------------------------------------
# build_agent_prompt — returns non-empty string
# ---------------------------------------------------------------------------


class TestBuildAgentPromptNonEmpty(unittest.TestCase):
    def test_build_agent_prompt_returns_non_empty_string(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(name="simple-stage")
            resolved = make_resolved_stage(spec=stage)
            prompt = build_agent_prompt(resolved, "test-workflow", tmp_dir)
            self.assertIsInstance(prompt, str)
            self.assertGreater(len(prompt), 0)


# ---------------------------------------------------------------------------
# build_dispatch_instruction
# ---------------------------------------------------------------------------


class TestBuildDispatchInstruction(unittest.TestCase):
    def test_returns_dict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(name="dispatch-stage")
            resolved = make_resolved_stage(spec=stage, index=0)
            result = build_dispatch_instruction(resolved, "test-workflow", tmp_dir)
            self.assertIsInstance(result, dict)

    def test_has_agent_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(name="dispatch-stage")
            resolved = make_resolved_stage(spec=stage, index=0)
            result = build_dispatch_instruction(resolved, "test-workflow", tmp_dir)
            self.assertIn("agent_type", result)

    def test_has_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(name="dispatch-stage")
            resolved = make_resolved_stage(spec=stage, index=0)
            result = build_dispatch_instruction(resolved, "test-workflow", tmp_dir)
            self.assertIn("prompt", result)
            self.assertIsInstance(result["prompt"], str)

    def test_has_workspace_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(name="dispatch-stage")
            resolved = make_resolved_stage(spec=stage, index=0)
            result = build_dispatch_instruction(resolved, "test-workflow", tmp_dir)
            self.assertIn("workspace_dir", result)
            # Resolve symlinks for macOS /var vs /private/var equivalence
            self.assertEqual(
                str(Path(result["workspace_dir"]).resolve()),
                str(Path(tmp_dir).resolve()),
            )

    # (g) isolation key is present in the payload and carries the agent's value
    def test_isolation_worktree_carried_through(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            agent = make_agent_spec(role="code-writer", isolation="worktree")
            stage = make_stage_spec(name="isolated-stage", agent=agent)
            resolved = make_resolved_stage(spec=stage, index=0)
            result = build_dispatch_instruction(resolved, "test-workflow", tmp_dir)
            self.assertIn("isolation", result)
            self.assertEqual(result["isolation"], "worktree")

    def test_isolation_none_carried_through(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            agent = make_agent_spec(role="researcher", isolation=None)
            stage = make_stage_spec(name="non-isolated-stage", agent=agent)
            resolved = make_resolved_stage(spec=stage, index=0)
            result = build_dispatch_instruction(resolved, "test-workflow", tmp_dir)
            self.assertIn("isolation", result)
            self.assertIsNone(result["isolation"])


# ---------------------------------------------------------------------------
# build_group_dispatch
# ---------------------------------------------------------------------------


class TestWorkspacePlaceholderResolved(unittest.TestCase):
    """``{workspace}`` in stage text must reach the agent as the real path.

    Trigger params are resolved at compile time; the workspace is not known
    until dispatch. Before this was resolved here, the Task body said
    ``{workspace}/outputs/x`` while the generated sections named the absolute
    path, and the agent had to guess the two were the same directory.
    """

    def _render(
        self, stage_kind: StageKind = StageKind.execute, **overrides: object
    ) -> tuple[str, str]:
        with tempfile.TemporaryDirectory() as tmp_dir:
            spec = make_stage_spec(name="s", kind=stage_kind, **overrides)
            prompt = build_agent_prompt(make_resolved_stage(spec=spec, index=1), "wf", tmp_dir)
            return prompt, str(Path(tmp_dir).resolve())

    def test_description_workspace_is_resolved(self) -> None:
        prompt, ws = self._render(description="Read {workspace}/outputs/threads.json first.")
        self.assertIn(f"Read {ws}/outputs/threads.json first.", prompt)
        self.assertNotIn("{workspace}", prompt)

    def test_isolated_stage_gets_the_shared_path(self) -> None:
        """In an isolated stage, {workspace} names the tree it must NOT write."""
        from workflow.models import AgentSpec

        prompt, ws = self._render(
            description="Do NOT write {workspace}/outputs/.",
            agent=AgentSpec(role="code-writer", isolation="worktree"),
        )
        self.assertIn(f"Do NOT write {ws}/outputs/.", prompt)
        self.assertNotIn("{workspace}", prompt)

    def test_validate_criteria_and_rules_are_resolved(self) -> None:
        spec = make_validation_spec(
            criteria=("{workspace}/outputs/a.json exists",),
            domain_rules=(
                make_domain_rule(
                    description="count rows in {workspace}/outputs/a.json",
                    source_cmd="wc -l {workspace}/outputs/a.json",
                ),
            ),
        )
        prompt, ws = self._render(stage_kind=StageKind.validate, validation=spec)
        self.assertIn(f"{ws}/outputs/a.json exists", prompt)
        self.assertIn(f"wc -l {ws}/outputs/a.json", prompt)
        self.assertNotIn("{workspace}", prompt)

    def test_review_fix_threads_renders_no_literal_workspace(self) -> None:
        """The workflow whose dry run exposed this: 61 literal tokens before."""
        from workflow.compiler import compile_workflow
        from workflow.parser import parse_workflow

        root = Path(__file__).resolve().parents[2]
        defn = parse_workflow(str(root / "workflows/code/review-fix-threads.yaml"))
        manifest = compile_workflow(defn, project_root=root, trigger_params={"pr_number": "405"})
        with tempfile.TemporaryDirectory() as tmp_dir:
            for name, stage in manifest.resolved_stages.items():
                with self.subTest(stage=name):
                    prompt = build_agent_prompt(stage, defn.name, tmp_dir)
                    self.assertNotIn("{workspace}", prompt)


class TestFanOutPrompt(unittest.TestCase):
    """One rendered prompt serves every fan-out item; it must say so."""

    def _render(self, mode: str = "agent") -> str:
        from workflow.models import FanOutSpec

        spec = make_stage_spec(
            name="fix",
            kind=StageKind.execute,
            description="Fix group {index}.",
            fan_out=FanOutSpec(source="dispatch", field="items", key="index", mode=mode),
        )
        return build_agent_prompt(make_resolved_stage(spec=spec, index=5), "wf", "/ws")

    def test_explains_the_per_item_placeholder(self) -> None:
        prompt = self._render()
        self.assertIn("## Fan-out", prompt)
        self.assertIn("one agent per element of `items` in the `dispatch` stage", prompt)

    def test_result_path_is_per_item(self) -> None:
        """Without the suffix every item's agent writes the same result file."""
        prompt = self._render()
        self.assertIn("/stages/005-fix-{fan_out_index}.json", prompt)
        self.assertNotIn("/stages/005-fix.json", prompt)

    def test_note_survives_orchestrator_substitution(self) -> None:
        """After both substitutions the note must not claim a placeholder is left."""
        rendered = self._render().replace("{index}", "3").replace("{fan_out_index}", "3")
        self.assertIn("Fix group 3.", rendered)
        self.assertIn("/stages/005-fix-3.json", rendered)
        self.assertNotIn("{index}", rendered)
        self.assertNotIn("{fan_out_index}", rendered)

    def test_untrusted_key_value_never_reaches_the_result_path(self) -> None:
        """PR #406 review: the key value is prior-stage JSON and may hold '../'.

        Substituting a hostile value for the key must leave the result path
        untouched; only the position placeholder numbers it.
        """
        from workflow.models import FanOutSpec

        spec = make_stage_spec(
            name="fix",
            kind=StageKind.execute,
            description="Fix {service}.",
            fan_out=FanOutSpec(source="dispatch", field="items", key="service"),
        )
        prompt = build_agent_prompt(make_resolved_stage(spec=spec, index=5), "wf", "/ws")
        rendered = prompt.replace("{service}", "../../etc").replace("{fan_out_index}", "0")
        self.assertIn("Fix ../../etc.", rendered)
        self.assertIn("/ws/stages/005-fix-0.json", rendered)
        self.assertNotIn("stages/005-fix-../", rendered)

    def test_worker_queue_fan_out_gets_no_agent_note(self) -> None:
        prompt = self._render(mode="worker_queue")
        self.assertNotIn("## Fan-out", prompt)
        self.assertIn("/stages/005-fix.json", prompt)

    def test_fan_out_note_explains_position_numbering(self) -> None:
        prompt = self._render()
        self.assertIn("not a trusted filename", prompt)
        self.assertIn("zero-based position in `items`", prompt)

    def test_plain_stage_has_no_fan_out_section(self) -> None:
        spec = make_stage_spec(name="plain", kind=StageKind.execute)
        prompt = build_agent_prompt(make_resolved_stage(spec=spec, index=2), "wf", "/ws")
        self.assertNotIn("## Fan-out", prompt)
        self.assertIn("/stages/002-plain.json", prompt)


class TestFanOutReservedKeys(unittest.TestCase):
    """PR #406 review: a fan_out.key equal to a dispatch placeholder name lets
    the untrusted item value overwrite that placeholder everywhere it is
    substituted, including the per-item result path.
    """

    def _spec(self, key: str) -> object:
        from workflow.models import FanOutSpec

        return make_stage_spec(
            name="fix",
            kind=StageKind.execute,
            description="Fix {" + key + "}.",
            fan_out=FanOutSpec(source="dispatch", field="items", key=key),
        )

    def test_key_fan_out_index_is_rejected(self) -> None:
        """'fan_out_index' collides with the per-item result-path placeholder."""
        spec = self._spec("fan_out_index")
        with self.assertRaises(ValueError) as ctx:
            build_agent_prompt(make_resolved_stage(spec=spec, index=5), "wf", "/ws")
        self.assertIn("fan_out_index", str(ctx.exception))
        self.assertIn("fix", str(ctx.exception))

    def test_key_workspace_is_rejected(self) -> None:
        """'workspace' collides with the {workspace} placeholder _resolve_ws fills."""
        spec = self._spec("workspace")
        with self.assertRaises(ValueError) as ctx:
            build_agent_prompt(make_resolved_stage(spec=spec, index=5), "wf", "/ws")
        self.assertIn("workspace", str(ctx.exception))

    def test_empty_key_is_rejected(self) -> None:
        """PR #406 round 13: an empty key read as "no fan-out" to the
        result-path suffix, so every item shared one completion file."""
        for key in ("", "  "):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "fan_out.key must be a non-empty name"):
                    build_agent_prompt(
                        make_resolved_stage(spec=self._spec(key), index=5), "wf", "/ws"
                    )

    def test_ordinary_key_still_builds_a_prompt(self) -> None:
        """Happy path: a non-reserved key renders normally, unaffected."""
        spec = self._spec("service")
        prompt = build_agent_prompt(make_resolved_stage(spec=spec, index=5), "wf", "/ws")
        self.assertIn("Fix {service}.", prompt)
        self.assertIn("/stages/005-fix-{fan_out_index}.json", prompt)


class TestBuildGroupDispatch(unittest.TestCase):
    def test_returns_list_of_dicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            resolved_stages = {
                f"stage-{i}": make_resolved_stage(spec=make_stage_spec(name=f"stage-{i}"), index=i)
                for i in range(3)
            }
            group = tuple(f"stage-{i}" for i in range(3))
            result = build_group_dispatch(group, resolved_stages, "test-workflow", tmp_dir)
            self.assertIsInstance(result, list)
            self.assertEqual(len(result), 3)
            for item in result:
                self.assertIsInstance(item, dict)

    def test_each_item_has_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            resolved_stages = {
                f"stage-{i}": make_resolved_stage(spec=make_stage_spec(name=f"stage-{i}"), index=i)
                for i in range(2)
            }
            group = tuple(f"stage-{i}" for i in range(2))
            result = build_group_dispatch(group, resolved_stages, "test-workflow", tmp_dir)
            for item in result:
                self.assertIn("prompt", item)


class TestSkillFanOutSummaryPropagatesFailure(unittest.TestCase):
    """PR #406 round 6: the orchestrator writes a failed per-position result
    for an unsafe fan-out key, but the skill's summary step never said the
    stage-level result must then be failed, so downstream stages could run."""

    def test_stage_summary_fails_when_any_item_failed(self) -> None:
        skill = Path(__file__).resolve().parents[2] / ".claude/skills/workflow/SKILL.md"
        text = " ".join(skill.read_text(encoding="utf-8").split())
        self.assertIn(
            'Its `status` is `"success"` only when EVERY per-position result is `"success"`', text
        )
        self.assertIn('write `"status": "failed"` and list each failed position in `errors`', text)
        self.assertIn("never write a successful summary over a failed item", text)


# ---------------------------------------------------------------------------
# SKILL.md copy-back completeness drift test
# ---------------------------------------------------------------------------


class TestSkillCopyBackCoversAllPrefixes(unittest.TestCase):
    """SKILL.md's copy-back rule must name every WORKSPACE_ROOT_PREFIXES entry.

    An isolated stage declaring ``writes_to: [context/x.json]`` (or any
    workspace-root prefix) leaves ``{workspace}/context/x.json`` missing and
    the completion check waits forever unless the orchestrator instructions say
    to copy that directory back.  This test ensures SKILL.md stays in sync with
    the authoritative prefix list in ``dispatch.py``.

    Teeth: remove a prefix from the copy-back paragraph and this test fails.
    Add a new prefix to WORKSPACE_ROOT_PREFIXES without updating SKILL.md and
    this test fails.
    """

    _SKILL = Path(__file__).resolve().parents[2] / ".claude/skills/workflow/SKILL.md"

    def _skill_text(self) -> str:
        return " ".join(self._SKILL.read_text(encoding="utf-8").split())

    def _copy_back_rule(self) -> str:
        """Return rule 7b only: from its heading up to rule 7c's heading.

        Searching the whole file proves nothing: words like ``context`` and
        ``outputs`` appear throughout SKILL.md, so a prefix dropped from the
        copy-back rule itself would still be "found" elsewhere.
        """
        text = self._skill_text()
        start = text.find("b. **Copy back")
        end = text.find("c. **Merge", start)
        self.assertGreater(start, -1, "rule 7b heading not found in SKILL.md")
        self.assertGreater(end, start, "rule 7c heading not found after 7b")
        return text[start:end]

    def test_every_workspace_root_prefix_named_in_copy_back_rule(self) -> None:
        """Rule 7b must name every prefix, backticked with its trailing slash."""
        rule = self._copy_back_rule()
        missing = [p for p in WORKSPACE_ROOT_PREFIXES if f"`{p}`" not in rule]
        self.assertEqual(
            missing,
            [],
            f"WORKSPACE_ROOT_PREFIXES entries absent from SKILL.md rule 7b: {missing}",
        )

    def test_skill_references_workspace_root_prefixes_constant(self) -> None:
        """SKILL.md must name the source of truth so the list stays in sync."""
        text = self._skill_text()
        self.assertIn("WORKSPACE_ROOT_PREFIXES", text)

    def test_isolated_agent_note_in_prompt_names_all_prefixes(self) -> None:
        """The completion section's isolated note must list every prefix dir.

        ``_completion`` in dispatch.py embeds a short list for the agent.  If
        it names only ``outputs/`` and ``stages/``, an agent writing
        ``context/x.json`` will not know it should land there.
        """
        from workflow.models import AgentSpec

        spec = make_stage_spec(
            name="iso",
            agent=AgentSpec(role="code-writer", isolation="worktree"),
            writes_to=("context/x.json",),
        )
        prompt = build_agent_prompt(make_resolved_stage(spec=spec, index=1), "wf", "/ws")
        for prefix in WORKSPACE_ROOT_PREFIXES:
            bare = prefix.rstrip("/")
            with self.subTest(prefix=prefix):
                self.assertIn(bare, prompt)


class TestIsolatedStageContextWritePath(unittest.TestCase):
    """An isolated stage with ``writes_to: context/x.json`` must render the
    output path under ``<your-cwd>/context/x.json``, not under
    ``<your-cwd>/outputs/context/x.json``.
    """

    def _prompt(self, writes_to: tuple[str, ...], isolation: str | None) -> str:
        from workflow.models import AgentSpec

        spec = make_stage_spec(
            name="ctx-stage",
            agent=AgentSpec(role="code-writer", isolation=isolation),
            writes_to=writes_to,
        )
        return build_agent_prompt(make_resolved_stage(spec=spec, index=3), "wf", "/ws")

    def test_isolated_context_path_not_under_outputs(self) -> None:
        prompt = self._prompt(("context/x.json",), "worktree")
        self.assertNotIn("<your-cwd>/outputs/context/x.json", prompt)
        self.assertNotIn("/ws/", prompt)

    def test_isolated_context_path_under_own_cwd(self) -> None:
        prompt = self._prompt(("context/x.json",), "worktree")
        self.assertIn("<your-cwd>/context/x.json", prompt)

    def test_non_isolated_context_path_under_workspace(self) -> None:
        prompt = self._prompt(("context/x.json",), None)
        self.assertIn("/ws/context/x.json", prompt)
        self.assertNotIn("/ws/outputs/context/x.json", prompt)


# ---------------------------------------------------------------------------
# writes_to resolution — one rule for the prompt and the dispatcher
# ---------------------------------------------------------------------------


class TestWritesToResolution(unittest.TestCase):
    """A ``context/...`` entry must resolve to ``{workspace}/context/...``.

    Every workflow that declares one (critique, optimize-code,
    design-criteria-*) tells its agents and readers to use
    ``{workspace}/context/...``. Before ``context/`` was a workspace-root
    prefix, the Output Files list said ``{workspace}/outputs/context/...`` for
    the same entry, so a single prompt named two different files.
    """

    def test_root_prefixes_resolve_against_the_workspace_root(self) -> None:
        for prefix in WORKSPACE_ROOT_PREFIXES:
            with self.subTest(prefix=prefix):
                self.assertEqual(writes_to_relpath(f"{prefix}x.json"), f"{prefix}x.json")

    def test_context_prefix_is_a_root_prefix(self) -> None:
        self.assertEqual(writes_to_relpath("context/concerns.json"), "context/concerns.json")

    def test_bare_name_goes_under_outputs(self) -> None:
        self.assertEqual(writes_to_relpath("report.json"), "outputs/report.json")

    def test_prefix_needs_its_slash(self) -> None:
        # "contextual.json" merely starts with the letters of a prefix.
        self.assertEqual(writes_to_relpath("contextual.json"), "outputs/contextual.json")

    def test_prompt_names_the_workspace_context_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            stage = make_stage_spec(
                name="prepare",
                kind=StageKind.gather,
                writes_to=("context/concerns.json", "report.json"),
            )
            prompt = build_agent_prompt(make_resolved_stage(spec=stage), "wf", tmp_dir)
            self.assertIn(f"{tmp_dir}/context/concerns.json", prompt)
            self.assertNotIn(f"{tmp_dir}/outputs/context/concerns.json", prompt)
            self.assertIn(f"{tmp_dir}/outputs/report.json", prompt)

    def test_local_dispatcher_writes_where_the_prompt_points(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            ws = Path(tmp_dir)
            stage = make_stage_spec(
                name="prepare",
                kind=StageKind.gather,
                writes_to=("context/concerns.json", "report.json"),
            )
            LocalDispatcher()._write_output_files(make_resolved_stage(spec=stage), {"k": 1}, ws)
            self.assertTrue((ws / "context" / "concerns.json").is_file())
            self.assertFalse((ws / "outputs" / "context" / "concerns.json").exists())
            self.assertTrue((ws / "outputs" / "report.json").is_file())


# ---------------------------------------------------------------------------
# Workspace instruction consistency — gather and other kinds
# ---------------------------------------------------------------------------


class TestWorkspaceInstructionConsistency(unittest.TestCase):
    """The ## Workspace section must not contain an unconditional
    "Write all output to: <ws>/outputs/" line, which contradicts writes_to
    entries that resolve to context/, validation/, etc.

    Instead the instruction must direct agents to the specific paths listed
    under Output Files and only fall back to outputs/ for bare filenames.
    """

    def _gather_prompt(
        self,
        writes_to: tuple[str, ...],
        ws: str = "/ws",
        isolation: str | None = None,
    ) -> str:
        from workflow.models import AgentSpec

        spec = make_stage_spec(
            name="gather-stage",
            kind=StageKind.gather,
            agent=AgentSpec(role="researcher", isolation=isolation),
            writes_to=writes_to,
        )
        return build_agent_prompt(make_resolved_stage(spec=spec, index=0), "wf", ws)

    def _execute_prompt(
        self,
        writes_to: tuple[str, ...],
        ws: str = "/ws",
        isolation: str | None = None,
    ) -> str:
        from workflow.models import AgentSpec

        spec = make_stage_spec(
            name="execute-stage",
            kind=StageKind.execute,
            agent=AgentSpec(role="code-writer", isolation=isolation),
            writes_to=writes_to,
        )
        return build_agent_prompt(make_resolved_stage(spec=spec, index=1), "wf", ws)

    def test_gather_with_context_and_bare_lists_correct_paths(self) -> None:
        prompt = self._gather_prompt(("context/target.md", "report.json"), ws="/ws")
        self.assertIn("/ws/context/target.md", prompt)
        self.assertIn("/ws/outputs/report.json", prompt)

    def test_gather_with_context_no_unconditional_outputs_line(self) -> None:
        prompt = self._gather_prompt(("context/target.md", "report.json"), ws="/ws")
        self.assertNotIn("Write all output to: /ws/outputs/", prompt)

    def test_gather_isolated_with_context_no_unconditional_outputs_line(self) -> None:
        prompt = self._gather_prompt(
            ("context/target.md", "report.json"),
            ws="/ws",
            isolation="worktree",
        )
        self.assertNotIn("Write all output to: <your-cwd>/outputs/", prompt)

    def test_gather_isolated_with_context_lists_own_cwd_paths(self) -> None:
        prompt = self._gather_prompt(
            ("context/target.md", "report.json"),
            ws="/ws",
            isolation="worktree",
        )
        self.assertIn("<your-cwd>/context/target.md", prompt)
        self.assertIn("<your-cwd>/outputs/report.json", prompt)

    def test_execute_with_context_and_bare_lists_correct_paths(self) -> None:
        prompt = self._execute_prompt(("context/target.md", "report.json"), ws="/ws")
        self.assertIn("/ws/context/target.md", prompt)
        self.assertIn("/ws/outputs/report.json", prompt)

    def test_gather_workspace_instruction_mentions_outputs_fallback(self) -> None:
        """The Workspace section must still tell agents where bare names land."""
        prompt = self._gather_prompt(("report.json",), ws="/ws")
        self.assertIn("/ws/outputs/", prompt)


if __name__ == "__main__":
    unittest.main()
