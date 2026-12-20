"""Tests for workflow.dispatch — KNOWN_ROLES and agent prompt building."""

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
from workflow.dispatch import KNOWN_ROLES, build_agent_prompt, build_dispatch_instruction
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


if __name__ == "__main__":
    unittest.main()
