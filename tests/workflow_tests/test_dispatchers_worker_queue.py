"""Tests for workflow.dispatchers — WorkerQueueDispatcher enqueue, pending status and trigger params."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.workflow_tests.helpers.factories import make_resolved_stage, make_stage_spec
from workflow.dispatchers import WorkerQueueDispatcher
from workflow.models import StageStatus

# ---------------------------------------------------------------------------
# WorkerQueueDispatcher
# ---------------------------------------------------------------------------


class TestWorkerQueueDispatcherEnqueuesJob(unittest.TestCase):
    """dispatch() calls worker.queue_ops.enqueue with a Job of the right type and payload."""

    def test_enqueue_called_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="queue-stage")
            stage = make_resolved_stage(spec=spec, index=0, cli_commands=("./bin/worker enqueue",))
            dispatcher = WorkerQueueDispatcher("my-workflow")

            with patch("worker.queue_ops.enqueue") as mock_enqueue:
                dispatcher.dispatch(stage, tmp_path)

            mock_enqueue.assert_called_once()

    def test_job_type_is_workflow_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="queue-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = WorkerQueueDispatcher("my-workflow")

            with patch("worker.queue_ops.enqueue") as mock_enqueue:
                dispatcher.dispatch(stage, tmp_path)

            mock_enqueue.assert_called_once()
            job = mock_enqueue.call_args[0][0]
            self.assertEqual(job.type, WorkerQueueDispatcher.JOB_TYPE)

    def test_job_payload_has_stage_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="queue-stage")
            stage = make_resolved_stage(spec=spec, index=2)
            dispatcher = WorkerQueueDispatcher("my-workflow")

            with patch("worker.queue_ops.enqueue") as mock_enqueue:
                dispatcher.dispatch(stage, tmp_path)

            mock_enqueue.assert_called_once()
            job = mock_enqueue.call_args[0][0]
            self.assertEqual(job.payload["stage_name"], "queue-stage")
            self.assertEqual(job.payload["stage_index"], 2)
            self.assertEqual(job.payload["workflow_name"], "my-workflow")
            self.assertIn("script", job.payload)


class TestWorkerQueueDispatcherReturnsPending(unittest.TestCase):
    """dispatch() returns a StageStatus.pending result."""

    def test_status_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="queue-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = WorkerQueueDispatcher("my-workflow")

            with patch("worker.queue_ops.enqueue"):
                result = dispatcher.dispatch(stage, tmp_path)

            self.assertEqual(result.status, StageStatus.pending)

    def test_data_contains_job_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="queue-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = WorkerQueueDispatcher("my-workflow")

            with patch("worker.queue_ops.enqueue"):
                result = dispatcher.dispatch(stage, tmp_path)

            self.assertIn("job_id", result.data)
            self.assertIn("queue-stage", result.data["job_id"])

    def test_job_id_contains_only_safe_characters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="stage/with:unsafe chars")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = WorkerQueueDispatcher("wf/with:unsafe")

            with patch("worker.queue_ops.enqueue") as mock_enqueue:
                dispatcher.dispatch(stage, tmp_path)

            mock_enqueue.assert_called_once()
            job_id = mock_enqueue.call_args[0][0].id
            self.assertRegex(job_id, r"^[A-Za-z0-9_\-]+$")


class TestWorkerQueueDispatcherTriggerParams(unittest.TestCase):
    """trigger_params are stored and threaded into the job payload."""

    def test_trigger_params_stored(self) -> None:
        dispatcher = WorkerQueueDispatcher("wf", {"env": "prod", "team": "mail"})
        self.assertEqual(dispatcher._trigger_params, {"env": "prod", "team": "mail"})

    def test_trigger_params_default_empty(self) -> None:
        dispatcher = WorkerQueueDispatcher("wf")
        self.assertEqual(dispatcher._trigger_params, {})

    def test_trigger_params_in_job_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            spec = make_stage_spec(name="tp-stage")
            stage = make_resolved_stage(spec=spec, index=0)
            dispatcher = WorkerQueueDispatcher("wf", {"env": "staging"})

            with patch("worker.queue_ops.enqueue") as mock_enqueue:
                dispatcher.dispatch(stage, tmp_path)

            mock_enqueue.assert_called_once()
            job = mock_enqueue.call_args[0][0]
            self.assertEqual(job.payload["trigger_params"], {"env": "staging"})


class TestWorkerQueueDispatcherDispatchGroup(unittest.TestCase):
    """dispatch_group enqueues all stages and returns results for each."""

    def test_all_stage_names_in_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            specs = [make_stage_spec(name=f"q-stage-{i}") for i in range(3)]
            stages = [make_resolved_stage(spec=specs[i], index=i) for i in range(3)]
            dispatcher = WorkerQueueDispatcher("batch-wf")

            with patch("worker.queue_ops.enqueue"):
                results = dispatcher.dispatch_group(stages, tmp_path)

            for i in range(3):
                self.assertIn(f"q-stage-{i}", results)

    def test_all_results_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            specs = [make_stage_spec(name=f"q-stage-{i}") for i in range(2)]
            stages = [make_resolved_stage(spec=specs[i], index=i) for i in range(2)]
            dispatcher = WorkerQueueDispatcher("batch-wf")

            with patch("worker.queue_ops.enqueue"):
                results = dispatcher.dispatch_group(stages, tmp_path)

            for result in results.values():
                self.assertEqual(result.status, StageStatus.pending)


class TestWorkerQueueDispatcherHandlerRegistered(unittest.TestCase):
    """workflow_stage handler must be present in worker.handlers.REGISTRY."""

    def test_workflow_stage_in_registry(self) -> None:
        from worker.handlers import REGISTRY

        self.assertIn(WorkerQueueDispatcher.JOB_TYPE, REGISTRY)

    def test_registry_handler_is_callable(self) -> None:
        from worker.handlers import REGISTRY, handle_workflow_stage

        handler = REGISTRY[WorkerQueueDispatcher.JOB_TYPE]
        self.assertIs(handler, handle_workflow_stage)

        job: dict[str, object] = {
            "payload": {"workflow_name": "wf", "stage_name": "s", "stage_index": 0}
        }
        ok, detail = handler(job)
        self.assertFalse(ok)
        self.assertEqual(detail, "workflow_stage job has neither script nor cli_commands")


if __name__ == "__main__":
    unittest.main()
