"""Tests for workflow.dispatch — skill copy-back, isolated write paths and workspace instruction consistency."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.helpers.factories import make_resolved_stage, make_stage_spec
from workflow.dispatch import WORKSPACE_ROOT_PREFIXES, build_agent_prompt, writes_to_relpath
from workflow.dispatchers import LocalDispatcher
from workflow.models import StageKind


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
