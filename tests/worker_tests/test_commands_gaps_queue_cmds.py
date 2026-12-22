"""Tests for worker/commands.py: enqueue, list, status, show commands."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from tests.worker_tests.helpers import QueueRootIsolationMixin


def _make_args(**kwargs) -> argparse.Namespace:
    defaults = {
        "type": "run_cli",
        "payload_json": "{}",
        "priority": 5,
        "max_attempts": 3,
        "not_before": "",
        "job_id": "",
    }
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


# ---------------------------------------------------------------------------
# EnqueueCommand
# ---------------------------------------------------------------------------


class TestEnqueueCommand(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_enqueue_command_creates_job(self):
        from worker import queue_ops as q
        from worker.commands import EnqueueCommand

        q.QUEUE_ROOT = self.root
        args = _make_args(type="run_cli", payload_json='{"cmd": ["echo"]}')
        with patch("worker.commands.emit_one"):
            rc = EnqueueCommand.run(args)
        self.assertEqual(rc, 0)

    def test_enqueue_command_invalid_json_returns_2(self):
        from worker import queue_ops as q
        from worker.commands import EnqueueCommand

        q.QUEUE_ROOT = self.root
        args = _make_args(payload_json="not-valid-json")
        rc = EnqueueCommand.run(args)
        self.assertEqual(rc, 2)

    def test_enqueue_command_non_object_json_returns_2(self):
        from worker import queue_ops as q
        from worker.commands import EnqueueCommand

        q.QUEUE_ROOT = self.root
        for raw in ('"bad"', "123", '[["message", "x"]]', "null"):
            with self.subTest(payload_json=raw), patch("worker.commands.emit_one") as emit:
                rc = EnqueueCommand.run(_make_args(payload_json=raw))
                self.assertEqual(rc, 2)
                emit.assert_not_called()
        self.assertEqual(list(self.root.rglob("*.json")), [])

    def test_enqueue_command_uses_provided_job_id(self):
        from worker import queue_ops as q
        from worker.commands import EnqueueCommand

        q.QUEUE_ROOT = self.root
        args = _make_args(job_id="my-custom-id")

        emitted = {}

        def capture(data, **kwargs):
            emitted.update(data)

        with patch("worker.commands.emit_one", side_effect=capture):
            EnqueueCommand.run(args)

        self.assertEqual(emitted["id"], "my-custom-id")

    def test_enqueue_command_generates_job_id_when_empty(self):
        from worker import queue_ops as q
        from worker.commands import EnqueueCommand

        q.QUEUE_ROOT = self.root
        args = _make_args(job_id="")

        emitted = {}

        def capture(data, **kwargs):
            emitted.update(data)

        with patch("worker.commands.emit_one", side_effect=capture):
            EnqueueCommand.run(args)

        self.assertTrue(emitted["id"])  # non-empty UUID

    def test_enqueue_command_emits_enqueued_true(self):
        from worker import queue_ops as q
        from worker.commands import EnqueueCommand

        q.QUEUE_ROOT = self.root
        args = _make_args()

        emitted = {}

        def capture(data, **kwargs):
            emitted.update(data)

        with patch("worker.commands.emit_one", side_effect=capture):
            EnqueueCommand.run(args)

        self.assertTrue(emitted["enqueued"])


# ---------------------------------------------------------------------------
# ListCommand
# ---------------------------------------------------------------------------


class TestListCommand(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_list_command_returns_zero(self):
        from worker import queue_ops as q
        from worker.commands import ListCommand

        q.QUEUE_ROOT = self.root
        with patch("worker.commands.emit_one"):
            rc = ListCommand.run(argparse.Namespace())
        self.assertEqual(rc, 0)

    def test_list_command_emits_counts(self):
        from worker import queue_ops as q
        from worker.commands import ListCommand

        q.QUEUE_ROOT = self.root

        emitted = {}

        def capture(data):
            emitted.update(data)

        with patch("worker.commands.emit_one", side_effect=capture):
            ListCommand.run(argparse.Namespace())

        for key in ("pending", "processing", "done", "error"):
            self.assertIn(key, emitted)


# ---------------------------------------------------------------------------
# StatusCommand
# ---------------------------------------------------------------------------


class TestStatusCommand(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_status_command_returns_zero(self):
        from worker import queue_ops as q
        from worker.commands import StatusCommand

        q.QUEUE_ROOT = self.root
        with patch("worker.commands.emit_one"):
            rc = StatusCommand.run(argparse.Namespace(text=False, json=False))
        self.assertEqual(rc, 0)

    def test_status_command_json_output(self):
        from worker import queue_ops as q
        from worker.commands import StatusCommand

        q.QUEUE_ROOT = self.root

        emitted = {}

        def capture(data):
            emitted.update(data)

        with patch("worker.commands.emit_one", side_effect=capture):
            StatusCommand.run(argparse.Namespace(text=False, json=True))

        self.assertIn("counts", emitted)

    def test_status_command_text_output(self):
        import contextlib

        from worker import queue_ops as q
        from worker.commands import StatusCommand

        q.QUEUE_ROOT = self.root

        args = argparse.Namespace(text=True, json=False, with_throughput=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = StatusCommand.run(args)

        self.assertEqual(rc, 0)
        self.assertIn("Queue root", buf.getvalue())

    def test_status_command_text_with_throughput_no_logfile(self):
        import contextlib

        from worker import queue_ops as q
        from worker.commands import StatusCommand

        q.QUEUE_ROOT = self.root

        args = argparse.Namespace(text=True, json=False, with_throughput=True)
        buf = io.StringIO()
        with patch("worker.commands.Path.cwd", return_value=Path(self.tmp.name)):
            with contextlib.redirect_stdout(buf):
                rc = StatusCommand.run(args)

        self.assertEqual(rc, 0)
        # No log file exists, so no throughput line
        self.assertNotIn("Throughput", buf.getvalue())

    def test_calculate_throughput_returns_string_with_log(self):
        from worker._helpers import DATE_FORMAT_YMD
        from worker.commands import StatusCommand

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "_data" / "logs"
            log_dir.mkdir(parents=True)
            ymd = datetime.now(UTC).strftime(DATE_FORMAT_YMD)
            log_path = log_dir / f"perf-worker-{ymd}.jsonl"
            # Write two matching log entries
            for i in range(2):
                ts = f"2026-07-29T10:0{i}:00Z"
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {"ts": ts, "args": ["daemon", "run_cli", "ok"], "duration_ms": 1000}
                        )
                        + "\n"
                    )
            with patch("worker.commands.Path.cwd", return_value=root):
                result = StatusCommand._calculate_throughput()

        self.assertIsNotNone(result)
        self.assertIn("Throughput", result)

    def test_calculate_throughput_returns_none_no_matching_rows(self):
        from worker._helpers import DATE_FORMAT_YMD
        from worker.commands import StatusCommand

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "_data" / "logs"
            log_dir.mkdir(parents=True)
            ymd = datetime.now(UTC).strftime(DATE_FORMAT_YMD)
            log_path = log_dir / f"perf-worker-{ymd}.jsonl"
            # Write rows that don't match ["daemon", "run_cli", "ok"]
            log_path.write_text(
                json.dumps({"ts": "2026-07-29T10:00:00Z", "args": ["other"], "duration_ms": 100})
                + "\n"
            )
            with patch("worker.commands.Path.cwd", return_value=root):
                result = StatusCommand._calculate_throughput()

        self.assertIsNone(result)

    def test_print_text_status_shows_all_sections(self):
        import contextlib

        from worker.commands import StatusCommand

        status_data = {
            "root": "/tmp/q",  # nosec B108
            "counts": {"pending": 1, "processing": 0, "done": 5, "error": 2},
            "pending_by_priority": {"5": 1},
            "oldest_pending_wait_sec": 30,
            "next_scheduled_in_sec": 120,
            "processing_oldest_age_sec": 0,
            "recent_error_ids": ["err1", "err2"],
        }
        args = argparse.Namespace(with_throughput=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            StatusCommand._print_text_status(status_data, args)

        out = buf.getvalue()
        self.assertIn("Queue root", out)
        self.assertIn("Counts", out)
        self.assertIn("Recent errors", out)
        self.assertIn("120s", out)

    @staticmethod
    def _render_status(status_data: dict, **arg_kwargs) -> list[str]:
        import contextlib

        from worker.commands import StatusCommand

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            StatusCommand._print_text_status(status_data, argparse.Namespace(**arg_kwargs))
        return buf.getvalue().splitlines()

    def test_print_text_status_placeholders_for_missing_optional_fields(self):
        lines = self._render_status({"root": "/q"}, with_throughput=False)

        self.assertIn("Counts: pending=0 processing=0 done=0 error=0", lines)
        self.assertIn("Pending by priority: {}", lines)
        self.assertIn("Oldest pending wait: 0s", lines)
        self.assertIn("Next scheduled in: -", lines)
        self.assertIn("Oldest processing age: 0s", lines)
        self.assertIn("Recent errors: -", lines)

    def test_print_text_status_next_scheduled_zero_is_not_placeholder(self):
        absent = self._render_status({"root": "/q"}, with_throughput=False)
        zero = self._render_status(
            {"root": "/q", "next_scheduled_in_sec": 0}, with_throughput=False
        )

        self.assertIn("Next scheduled in: -", absent)
        self.assertIn("Next scheduled in: 0s", zero)

    def test_print_text_status_ignores_non_dict_counts_and_non_list_error_ids(self):
        valid = self._render_status(
            {"root": "/q", "counts": {"pending": 4}, "recent_error_ids": ["e1"]},
            with_throughput=False,
        )
        malformed = self._render_status(
            {"root": "/q", "counts": "pending=4", "recent_error_ids": "e1"},
            with_throughput=False,
        )

        self.assertIn("Counts: pending=4 processing=0 done=0 error=0", valid)
        self.assertIn("Recent errors: e1", valid)
        self.assertIn("Counts: pending=0 processing=0 done=0 error=0", malformed)
        self.assertIn("Recent errors: -", malformed)

    def test_print_text_status_throughput_line_only_when_available(self):
        from worker.commands import StatusCommand

        data = {"root": "/q"}
        with patch.object(StatusCommand, "_calculate_throughput", return_value="Throughput: 9/min"):
            with_line = self._render_status(data, with_throughput=True)
            flag_off = self._render_status(data, with_throughput=False)
        with patch.object(StatusCommand, "_calculate_throughput", return_value=None):
            no_data = self._render_status(data, with_throughput=True)

        self.assertEqual(with_line[-1], "Throughput: 9/min")
        self.assertNotIn("Throughput: 9/min", flag_off)
        self.assertEqual(len(no_data), len(flag_off))
        self.assertEqual(len(with_line), len(flag_off) + 1)


# ---------------------------------------------------------------------------
# ShowCommand
# ---------------------------------------------------------------------------


class TestShowCommand(unittest.TestCase, QueueRootIsolationMixin):
    def setUp(self):
        self.setup_queue_root()

    def test_show_found_job_prints_content(self):
        import contextlib

        from worker import queue_ops as q
        from worker.commands import ShowCommand
        from worker.queue_ops import Job, enqueue

        q.QUEUE_ROOT = self.root
        enqueue(Job(id="show1", type="noop", payload={}), root=self.root)

        args = argparse.Namespace(id="show1")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ShowCommand.run(args)

        self.assertEqual(rc, 0)
        self.assertIn("show1", buf.getvalue())

    def test_show_missing_job_raises_cli_error(self):
        from core.cli_errors import CLIError
        from worker import queue_ops as q
        from worker.commands import ShowCommand
        from worker.queue_ops import _ensure_dirs

        q.QUEUE_ROOT = self.root
        _ensure_dirs(self.root)

        args = argparse.Namespace(id="no-such-job")
        with self.assertRaises(CLIError):
            ShowCommand.run(args)
