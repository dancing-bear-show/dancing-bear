"""Tests for workflow.compiler — parallel group computation and manifest creation."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.workflow_tests.helpers.factories import (
    make_output_spec,
    make_stage_spec,
    make_workflow_definition,
)
from workflow.compiler import WorkflowCompileError, compile_workflow, validate_dag_contracts
from workflow.models import OutputMode, StageKind, WorkflowDefinition
from workflow.parser import parse_workflow_str

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_linear_workflow() -> object:
    """Three stages A→B→C, each depending on the previous."""
    stage_a = make_stage_spec(name="a", kind=StageKind.gather)
    stage_b = make_stage_spec(name="b", kind=StageKind.propose, depends_on=("a",))
    stage_c = make_stage_spec(name="c", kind=StageKind.execute, depends_on=("b",))
    return make_workflow_definition(
        name="linear",
        stages=(stage_a, stage_b, stage_c),
    )


def _make_parallel_workflow() -> object:
    """Three independent stages — no dependencies."""
    return make_workflow_definition(
        name="parallel",
        stages=(
            make_stage_spec(name="x"),
            make_stage_spec(name="y"),
            make_stage_spec(name="z"),
        ),
    )


def _make_diamond_workflow() -> object:
    """Diamond: A and B are dep-free; C depends on both."""
    stage_a = make_stage_spec(name="a")
    stage_b = make_stage_spec(name="b")
    stage_c = make_stage_spec(name="c", depends_on=("a", "b"))
    return make_workflow_definition(
        name="diamond",
        stages=(stage_a, stage_b, stage_c),
    )


# ---------------------------------------------------------------------------
# Happy path — parallel group computation
# ---------------------------------------------------------------------------


class TestLinearWorkflow(unittest.TestCase):
    """A→B→C produces 3 groups of 1."""

    def setUp(self) -> None:
        wf = _make_linear_workflow()
        self.manifest = compile_workflow(wf)  # type: ignore[arg-type]

    def test_group_count(self) -> None:
        self.assertEqual(len(self.manifest.parallel_groups), 3)

    def test_each_group_has_one_stage(self) -> None:
        for group in self.manifest.parallel_groups:
            self.assertEqual(len(group), 1)

    def test_stage_order(self) -> None:
        names = [group[0] for group in self.manifest.parallel_groups]
        self.assertEqual(names, ["a", "b", "c"])


class TestParallelWorkflow(unittest.TestCase):
    """Three independent stages produce 1 group of 3."""

    def setUp(self) -> None:
        wf = _make_parallel_workflow()
        self.manifest = compile_workflow(wf)  # type: ignore[arg-type]

    def test_group_count(self) -> None:
        self.assertEqual(len(self.manifest.parallel_groups), 1)

    def test_all_stages_in_one_group(self) -> None:
        self.assertEqual(set(self.manifest.parallel_groups[0]), {"x", "y", "z"})


class TestDiamondWorkflow(unittest.TestCase):
    """Diamond: Group 0 = {A, B}, Group 1 = {C}."""

    def setUp(self) -> None:
        wf = _make_diamond_workflow()
        self.manifest = compile_workflow(wf)  # type: ignore[arg-type]

    def test_group_count(self) -> None:
        self.assertEqual(len(self.manifest.parallel_groups), 2)

    def test_first_group_has_a_and_b(self) -> None:
        self.assertEqual(set(self.manifest.parallel_groups[0]), {"a", "b"})

    def test_second_group_has_c(self) -> None:
        self.assertEqual(self.manifest.parallel_groups[1], ("c",))


class TestHumanGateIsolation(unittest.TestCase):
    """A stage with human_gate=True is isolated into its own group."""

    def test_gated_stage_alone_in_group(self) -> None:
        stage_a = make_stage_spec(name="a")
        stage_gated = make_stage_spec(name="gated", human_gate=True)
        stage_c = make_stage_spec(name="c")
        wf = make_workflow_definition(stages=(stage_a, stage_gated, stage_c))
        manifest = compile_workflow(wf)
        gated_groups = [g for g in manifest.parallel_groups if "gated" in g]
        self.assertEqual(len(gated_groups), 1)
        self.assertEqual(gated_groups[0], ("gated",))

    def test_non_gated_stages_share_group(self) -> None:
        stage_a = make_stage_spec(name="a")
        stage_gated = make_stage_spec(name="gated", human_gate=True)
        stage_c = make_stage_spec(name="c")
        wf = make_workflow_definition(stages=(stage_a, stage_gated, stage_c))
        manifest = compile_workflow(wf)
        normal_groups = [g for g in manifest.parallel_groups if "gated" not in g]
        all_normal: set[str] = set()
        for g in normal_groups:
            all_normal.update(g)
        self.assertIn("a", all_normal)
        self.assertIn("c", all_normal)


# ---------------------------------------------------------------------------
# Stage indexing and manifest metadata
# ---------------------------------------------------------------------------


class TestStageIndexing(unittest.TestCase):
    """Resolved stages have correct sequential index values."""

    def test_indices_are_sequential(self) -> None:
        wf = _make_linear_workflow()
        manifest = compile_workflow(wf)  # type: ignore[arg-type]
        indices = sorted(rs.index for rs in manifest.resolved_stages.values())
        self.assertEqual(indices, list(range(len(manifest.resolved_stages))))

    def test_first_group_stage_has_index_zero(self) -> None:
        wf = _make_linear_workflow()
        manifest = compile_workflow(wf)  # type: ignore[arg-type]
        first_name = manifest.parallel_groups[0][0]
        self.assertEqual(manifest.resolved_stages[first_name].index, 0)


class TestManifestMetadata(unittest.TestCase):
    """WorkflowManifest has compiled_at and manifest_version set."""

    def setUp(self) -> None:
        wf = make_workflow_definition()
        self.manifest = compile_workflow(wf)

    def test_compiled_at_is_set(self) -> None:
        self.assertNotEqual(self.manifest.compiled_at, "")

    def test_compiled_at_looks_like_iso8601(self) -> None:
        self.assertIn("T", self.manifest.compiled_at)

    def test_manifest_version_is_one(self) -> None:
        self.assertEqual(self.manifest.manifest_version, 1)


# ---------------------------------------------------------------------------
# Template resolution
# ---------------------------------------------------------------------------


class TestTemplateResolution(unittest.TestCase):
    """Template and writing guide refs are loaded from project_root."""

    def test_ref_loaded_when_file_exists(self) -> None:
        cases = (
            ("template", "TEMPLATE.md", "template_ref", "# Template content", "template_content"),
            (
                "writing_guide",
                "WRITING_GUIDE.md",
                "writing_guide_ref",
                "# Writing guide",
                "guide_content",
            ),
        )
        for case_name, filename, ref_kwarg, content, resolved_attr in cases:
            with self.subTest(case_name):
                with tempfile.TemporaryDirectory() as tmp_dir:
                    tmp_path = Path(tmp_dir)
                    ref_dir = tmp_path / "templates" / "test"
                    ref_dir.mkdir(parents=True)
                    ref_file = ref_dir / filename
                    ref_file.write_text(content, encoding="utf-8")

                    output = make_output_spec(
                        name="out",
                        mode=OutputMode.template,
                        **{ref_kwarg: f"templates/test/{filename}"},
                    )
                    stage = make_stage_spec(name="compose", outputs=(output,))
                    wf = make_workflow_definition(stages=(stage,))
                    manifest = compile_workflow(wf, project_root=tmp_path)

                    resolved = manifest.resolved_stages["compose"]
                    self.assertEqual(getattr(resolved, resolved_attr), content)

    def test_missing_template_raises_compile_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            output = make_output_spec(
                name="out",
                mode=OutputMode.template,
                template_ref="templates/nonexistent/TEMPLATE.md",
            )
            stage = make_stage_spec(name="compose", outputs=(output,))
            wf = make_workflow_definition(stages=(stage,))

            with self.assertRaisesRegex(WorkflowCompileError, "template not found"):
                compile_workflow(wf, project_root=tmp_path)

    def test_missing_writing_guide_raises_compile_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            output = make_output_spec(
                name="out",
                mode=OutputMode.template,
                writing_guide_ref="templates/nonexistent/WRITING_GUIDE.md",
            )
            stage = make_stage_spec(name="compose", outputs=(output,))
            wf = make_workflow_definition(stages=(stage,))

            with self.assertRaisesRegex(WorkflowCompileError, "writing guide not found"):
                compile_workflow(wf, project_root=tmp_path)


class TestValidateDagContractsRejections(unittest.TestCase):
    """validate_dag_contracts() on hand-built definitions the parser would refuse.

    The catalog gate only ever feeds it parsed (hence already-consistent)
    definitions, so the unknown-upstream raise and the missing-writes_to
    warning are exercised here on a definition built by hand.
    """

    _YAML = (
        "name: n\nversion: '1'\ndescription: d\ntrigger:\n  source: x\nstages:\n"
        "  - name: up\n    kind: gather\n    description: d\n    agent:\n      role: r\n"
        "{writes}"
        "  - name: down\n    kind: gather\n    description: d\n    agent:\n      role: r\n"
        "    depends_on: [up]\n    reads_from: [up]\n"
    )

    def _definition(self, *, writes: bool) -> WorkflowDefinition:
        extra = "    writes_to: [out.json]\n" if writes else ""
        return parse_workflow_str(self._YAML.format(writes=extra))

    def test_unknown_upstream_raises_compile_error(self) -> None:
        defn = self._definition(writes=True)
        down = replace(defn.stages[1], reads_from=("ghost",))
        broken = replace(defn, stages=(defn.stages[0], down))
        with self.assertRaisesRegex(
            WorkflowCompileError, "Stage 'down' reads_from unknown stage 'ghost'"
        ):
            validate_dag_contracts(broken)
        self.assertEqual(validate_dag_contracts(defn), [])

    def test_upstream_without_writes_to_warns(self) -> None:
        warnings = validate_dag_contracts(self._definition(writes=False))
        self.assertEqual([(w.stage, w.upstream) for w in warnings], [("down", "up")])
        self.assertIn("declares no writes_to outputs", warnings[0].message)
        self.assertEqual(validate_dag_contracts(self._definition(writes=True)), [])


if __name__ == "__main__":
    unittest.main()
