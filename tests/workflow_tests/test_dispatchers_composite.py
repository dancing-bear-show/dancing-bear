"""Tests for workflow.dispatchers — CompositeDispatcher routing to local, skill and worker-queue executors.

Sibling modules: test_dispatchers_local.py and test_dispatchers_skill.py hold failure-propagation cases."""

from __future__ import annotations

import subprocess  # nosec B404 - subprocess imported deliberately; individual call sites carry their own B602/B603 review
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.workflow_tests.helpers.factories import (
    make_output_spec,
    make_resolved_stage,
    make_stage_spec,
)
from workflow.dispatchers import CompositeDispatcher
from workflow.models import (
    OutputMode,
    StageKind,
    StageStatus,
)

# ---------------------------------------------------------------------------
# CompositeDispatcher
# ---------------------------------------------------------------------------


class TestCompositeDispatcherRoutesInvokeToLocal(unittest.TestCase):
    """Stage with only invoke outputs → LocalDispatcher handles it."""

    def test_invoke_only_stage_uses_local_dispatcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            output = make_output_spec(name="data", mode=OutputMode.invoke)
            spec = make_stage_spec(name="invoke-only", outputs=(output,))
            stage = make_resolved_stage(spec=spec, cli_commands=("echo test",))
            dispatcher = CompositeDispatcher("test-workflow")

            with (
                patch.object(
                    dispatcher._local, "dispatch", wraps=dispatcher._local.dispatch
                ) as mock_local,
                patch.object(
                    dispatcher._skill, "dispatch", wraps=dispatcher._skill.dispatch
                ) as mock_skill,
            ):
                with patch(
                    "workflow.dispatchers.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        args=[],
                        returncode=0,
                        stdout="test",
                        stderr="",
                    ),
                ):
                    dispatcher.dispatch(stage, tmp_path)

            mock_local.assert_called_once()
            mock_skill.assert_not_called()


class TestCompositeDispatcherRoutesToSkill(unittest.TestCase):
    """Stages the SkillDispatcher owns (generate output, validate kind, template output)."""

    def test_routes_to_skill_dispatcher(self) -> None:
        cases = (
            ("generate_output", "report", OutputMode.generate, StageKind.gather),
            ("validate_kind", "findings", OutputMode.invoke, StageKind.validate),
            ("template_output", "doc", OutputMode.template, StageKind.gather),
        )
        for case_name, output_name, output_mode, stage_kind in cases:
            with self.subTest(case_name):
                with tempfile.TemporaryDirectory() as tmp_dir:
                    tmp_path = Path(tmp_dir)
                    output = make_output_spec(name=output_name, mode=output_mode)
                    spec = make_stage_spec(
                        name=f"{case_name}-stage", kind=stage_kind, outputs=(output,)
                    )
                    stage = make_resolved_stage(spec=spec)
                    dispatcher = CompositeDispatcher("test-workflow")

                    with (
                        patch.object(
                            dispatcher._skill, "dispatch", wraps=dispatcher._skill.dispatch
                        ) as mock_skill,
                        patch.object(
                            dispatcher._local, "dispatch", wraps=dispatcher._local.dispatch
                        ) as mock_local,
                    ):
                        dispatcher.dispatch(stage, tmp_path)

                    mock_skill.assert_called_once()
                    mock_local.assert_not_called()


class TestCompositeDispatcherDispatchGroup(unittest.TestCase):
    """dispatch_group routes each stage to the correct sub-dispatcher."""

    def test_mixed_group_routes_correctly(self) -> None:
        """Invoke stage goes to local; generate stage goes to skill."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            invoke_output = make_output_spec(name="data", mode=OutputMode.invoke)
            invoke_spec = make_stage_spec(name="invoke-stage", outputs=(invoke_output,))
            invoke_stage = make_resolved_stage(spec=invoke_spec, index=0, cli_commands=("echo hi",))

            gen_output = make_output_spec(name="report", mode=OutputMode.generate)
            gen_spec = make_stage_spec(name="gen-stage", outputs=(gen_output,))
            gen_stage = make_resolved_stage(spec=gen_spec, index=1)

            dispatcher = CompositeDispatcher("test-workflow")

            with patch(
                "workflow.dispatchers.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    args=[],
                    returncode=0,
                    stdout="hi",
                    stderr="",
                ),
            ):
                results = dispatcher.dispatch_group([invoke_stage, gen_stage], tmp_path)

            self.assertIn("invoke-stage", results)
            self.assertIn("gen-stage", results)
            self.assertEqual(results["invoke-stage"].status, StageStatus.success)
            self.assertEqual(results["gen-stage"].status, StageStatus.pending)


class TestCompositeDispatcherRoutesWorkerQueueExecutor(unittest.TestCase):
    """Stage with executor='worker_queue' → WorkerQueueDispatcher handles it."""

    def test_worker_queue_executor_uses_worker_queue_dispatcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            output = make_output_spec(name="result", mode=OutputMode.invoke)
            spec = make_stage_spec(name="bg-stage", outputs=(output,), executor="worker_queue")
            stage = make_resolved_stage(spec=spec)
            dispatcher = CompositeDispatcher("test-workflow")

            with (
                patch.object(
                    dispatcher._worker_queue, "dispatch", wraps=dispatcher._worker_queue.dispatch
                ) as mock_wq,
                patch.object(
                    dispatcher._skill, "dispatch", wraps=dispatcher._skill.dispatch
                ) as mock_skill,
                patch.object(
                    dispatcher._local, "dispatch", wraps=dispatcher._local.dispatch
                ) as mock_local,
                patch("worker.queue_ops.enqueue"),
            ):
                dispatcher.dispatch(stage, tmp_path)

            mock_wq.assert_called_once()
            mock_skill.assert_not_called()
            mock_local.assert_not_called()


class TestCompositeDispatcherTriggerParams(unittest.TestCase):
    """trigger_params must reach the WorkerQueueDispatcher."""

    def test_constructor_threads_trigger_params_into_worker_queue(self) -> None:
        dispatcher = CompositeDispatcher(
            "test-workflow",
            trigger_params={"team": "mail", "env": "prod"},
        )
        self.assertEqual(
            dispatcher._worker_queue._trigger_params,
            {
                "team": "mail",
                "env": "prod",
            },
        )

    def test_constructor_defaults_to_empty_trigger_params(self) -> None:
        dispatcher = CompositeDispatcher("test-workflow")
        self.assertEqual(dispatcher._worker_queue._trigger_params, {})


if __name__ == "__main__":
    unittest.main()
