"""Tests for workflow.dispatchers — SkillDispatcher dispatch files, pending status and resume.

Sibling modules: test_dispatchers_local.py and test_dispatchers_skill.py hold further cases."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.helpers.factories import (
    make_resolved_stage,
    make_stage_result,
    make_stage_spec,
)
from workflow.dispatchers import SkillDispatcher
from workflow.models import StageStatus
from workflow.persistence import write_stage_result

# ---------------------------------------------------------------------------
# SkillDispatcher
# ---------------------------------------------------------------------------


class TestSkillDispatcherWritesDispatchJson(unittest.TestCase):
    """Stage dispatched → dispatch/{index:03d}-{name}.json created."""

    def test_dispatch_file_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="doc-stage")
            stage = make_resolved_stage(spec=spec, index=2)
            dispatcher = SkillDispatcher("test-workflow")

            dispatcher.dispatch(stage, tmp_path)

            self.assertTrue((tmp_path / "dispatch" / "002-doc-stage.json").exists())


class TestSkillDispatcherDispatchJsonContent(unittest.TestCase):
    """Dispatch file contains agent_type, prompt, workspace_dir."""

    def test_dispatch_file_has_agent_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="write-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = SkillDispatcher("my-workflow")

            dispatcher.dispatch(stage, tmp_path)

            content = json.loads(
                (tmp_path / "dispatch" / "000-write-stage.json").read_text(encoding="utf-8")
            )
            self.assertIn("agent_type", content)

    def test_dispatch_file_has_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="write-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = SkillDispatcher("my-workflow")

            dispatcher.dispatch(stage, tmp_path)

            content = json.loads(
                (tmp_path / "dispatch" / "000-write-stage.json").read_text(encoding="utf-8")
            )
            self.assertIn("prompt", content)
            self.assertIsInstance(content["prompt"], str)
            self.assertGreater(len(content["prompt"]), 0)

    def test_dispatch_file_has_workspace_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="write-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = SkillDispatcher("my-workflow")

            dispatcher.dispatch(stage, tmp_path)

            content = json.loads(
                (tmp_path / "dispatch" / "000-write-stage.json").read_text(encoding="utf-8")
            )
            self.assertIn("workspace_dir", content)


class TestSkillDispatcherReturnsPendingStatus(unittest.TestCase):
    """Stage without existing result → StageStatus.pending."""

    def test_status_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="pending-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = SkillDispatcher("test-workflow")

            result = dispatcher.dispatch(stage, tmp_path)

            self.assertEqual(result.status, StageStatus.pending)

    def test_data_contains_dispatch_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="pending-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = SkillDispatcher("test-workflow")

            result = dispatcher.dispatch(stage, tmp_path)

            self.assertIn("dispatch_file", result.data)


class TestSkillDispatcherResumeWithExistingResult(unittest.TestCase):
    """Write a stage result first, then dispatch → returns the existing result."""

    def test_returns_existing_result_not_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="done-stage")
            stage = make_resolved_stage(spec=spec, index=1)
            existing = make_stage_result(
                stage_name="done-stage",
                stage_index=1,
                status=StageStatus.success,
            )
            write_stage_result(tmp_path, existing)

            dispatcher = SkillDispatcher("test-workflow")
            result = dispatcher.dispatch(stage, tmp_path)

            self.assertEqual(result.status, StageStatus.success)
            self.assertEqual(result.stage_name, "done-stage")

    def test_dispatch_file_still_written_on_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="done-stage")
            stage = make_resolved_stage(spec=spec, index=1)
            existing = make_stage_result(
                stage_name="done-stage",
                stage_index=1,
                status=StageStatus.success,
            )
            write_stage_result(tmp_path, existing)

            dispatcher = SkillDispatcher("test-workflow")
            dispatcher.dispatch(stage, tmp_path)

            self.assertTrue((tmp_path / "dispatch" / "001-done-stage.json").exists())


class TestSkillDispatcherDispatchGroup(unittest.TestCase):
    """3 stages → 3 dispatch files written."""

    def test_all_dispatch_files_created(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            specs = [make_stage_spec(name=f"stage-{i}") for i in range(3)]
            stages = [make_resolved_stage(spec=specs[i], index=i) for i in range(3)]
            dispatcher = SkillDispatcher("batch-workflow")

            dispatcher.dispatch_group(stages, tmp_path)

            for i in range(3):
                self.assertTrue((tmp_path / "dispatch" / f"{i:03d}-stage-{i}.json").exists())

    def test_all_stage_names_in_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            specs = [make_stage_spec(name=f"stage-{i}") for i in range(3)]
            stages = [make_resolved_stage(spec=specs[i], index=i) for i in range(3)]
            dispatcher = SkillDispatcher("batch-workflow")

            results = dispatcher.dispatch_group(stages, tmp_path)

            for i in range(3):
                self.assertIn(f"stage-{i}", results)


if __name__ == "__main__":
    unittest.main()
