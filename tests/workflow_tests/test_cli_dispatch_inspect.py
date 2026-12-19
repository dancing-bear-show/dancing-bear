"""Tests for the workflow.cli_dispatch_inspect list/status/resume handlers.

Tests for workflow.cli_dispatch — subcommand handlers and shared helpers.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli_errors import CLIError
from tests.workflow_tests.helpers.cli_dispatch import _MINIMAL_YAML
from tests.workflow_tests.helpers.factories import make_cli_args as _make_args
from tests.workflow_tests.helpers.factories import make_stage_result, make_workflow_manifest
from workflow.cli_dispatch_inspect import (
    _build_stage_row,
    _cmd_list,
    _cmd_resume,
    _cmd_status,
    _stage_names_from_manifest,
    _stage_names_from_plan,
)
from workflow.models import StageStatus

# ---------------------------------------------------------------------------
# _stage_names_from_plan
# ---------------------------------------------------------------------------


class TestStageNamesFromPlan(unittest.TestCase):
    def test_returns_empty_when_no_plan_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            names = _stage_names_from_plan(Path(tmp_dir))
            self.assertEqual(names, [])

    def test_returns_stage_names_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            plan = {
                "parallel_groups": [
                    {"stages": ["gather"]},
                    {"stages": ["propose", "validate"]},
                ]
            }
            (Path(tmp_dir) / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            names = _stage_names_from_plan(Path(tmp_dir))
            self.assertEqual(names, ["gather", "propose", "validate"])

    def test_returns_empty_on_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            (Path(tmp_dir) / "plan.json").write_text("not-json{{{", encoding="utf-8")
            names = _stage_names_from_plan(Path(tmp_dir))
            self.assertEqual(names, [])

    def test_returns_empty_when_parallel_groups_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            (Path(tmp_dir) / "plan.json").write_text('{"other": 1}', encoding="utf-8")
            names = _stage_names_from_plan(Path(tmp_dir))
            self.assertEqual(names, [])


# ---------------------------------------------------------------------------
# _stage_names_from_manifest
# ---------------------------------------------------------------------------


class TestStageNamesFromManifest(unittest.TestCase):
    def test_returns_empty_when_no_manifest_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            names = _stage_names_from_manifest(Path(tmp_dir))
            self.assertEqual(names, [])

    def test_returns_stage_names_from_parallel_groups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            manifest = {
                "parallel_groups": [
                    ["gather"],
                    ["propose"],
                ]
            }
            (Path(tmp_dir) / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            names = _stage_names_from_manifest(Path(tmp_dir))
            self.assertEqual(names, ["gather", "propose"])

    def test_returns_empty_on_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            (Path(tmp_dir) / "manifest.json").write_text("{bad}", encoding="utf-8")
            names = _stage_names_from_manifest(Path(tmp_dir))
            self.assertEqual(names, [])


# ---------------------------------------------------------------------------
# _build_stage_row
# ---------------------------------------------------------------------------


class TestBuildStageRow(unittest.TestCase):
    def test_none_status_marks_needs_run(self) -> None:
        row = _build_stage_row("gather", None)
        self.assertEqual(row["needs_run"], "yes")
        self.assertEqual(row["status"], "-")
        self.assertEqual(row["stage"], "gather")

    def test_success_status_marks_no_rerun(self) -> None:
        row = _build_stage_row("gather", StageStatus.success)
        self.assertEqual(row["needs_run"], "no")
        self.assertEqual(row["status"], "success")

    def test_failed_status_marks_needs_run(self) -> None:
        row = _build_stage_row("propose", StageStatus.failed)
        self.assertEqual(row["needs_run"], "yes")
        self.assertIn("failed", str(row["reason"]))

    def test_pending_status_marks_needs_run(self) -> None:
        row = _build_stage_row("validate", StageStatus.pending)
        self.assertEqual(row["needs_run"], "yes")

    def test_skipped_status_marks_needs_run(self) -> None:
        row = _build_stage_row("optional", StageStatus.skipped)
        self.assertEqual(row["needs_run"], "yes")


# ---------------------------------------------------------------------------
# _cmd_list
# ---------------------------------------------------------------------------


class TestCmdList(unittest.TestCase):
    def test_returns_one_when_no_workflows_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            args = _make_args(format="json")
            with patch("os.getcwd", return_value=tmp_dir), patch("sys.stderr", io.StringIO()):
                rc = _cmd_list(args)
            self.assertEqual(rc, 1)

    def test_returns_zero_and_lists_yaml_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            wf_dir = tmp_path / "workflows" / "code"
            wf_dir.mkdir(parents=True)
            (wf_dir / "a.yaml").write_text(_MINIMAL_YAML, encoding="utf-8")
            args = _make_args(format="json")
            out = io.StringIO()
            with patch("os.getcwd", return_value=tmp_dir), patch("sys.stdout", out):
                rc = _cmd_list(args)
            self.assertEqual(rc, 0)
            rows = json.loads(out.getvalue())
            self.assertIsInstance(rows, list)
            self.assertEqual(len(rows), 1)

    def test_parse_error_still_listed_with_error_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            wf_dir = tmp_path / "workflows"
            wf_dir.mkdir()
            (wf_dir / "broken.yaml").write_text("invalid: {{{", encoding="utf-8")
            args = _make_args(format="json")
            out = io.StringIO()
            with patch("os.getcwd", return_value=tmp_dir), patch("sys.stdout", out):
                rc = _cmd_list(args)
            self.assertEqual(rc, 0)
            rows = json.loads(out.getvalue())
            self.assertTrue(any("parse error" in r.get("description", "") for r in rows))

    def test_returns_one_when_no_yaml_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            (tmp_path / "workflows").mkdir()
            args = _make_args(format="json")
            with patch("os.getcwd", return_value=tmp_dir), patch("sys.stderr", io.StringIO()):
                rc = _cmd_list(args)
            self.assertEqual(rc, 1)


# ---------------------------------------------------------------------------
# _cmd_status
# ---------------------------------------------------------------------------


class TestCmdStatus(unittest.TestCase):
    def test_returns_one_when_workspace_missing(self) -> None:
        args = _make_args(workspace_dir="/no/such/workspace", format="json")
        with patch("sys.stderr", io.StringIO()):
            rc = _cmd_status(args)
        self.assertEqual(rc, 1)

    def test_returns_one_when_no_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            args = _make_args(workspace_dir=tmp_dir, format="json")
            with patch("sys.stderr", io.StringIO()):
                rc = _cmd_status(args)
            self.assertEqual(rc, 1)

    def test_returns_zero_when_results_exist(self) -> None:
        from workflow.persistence import write_stage_result

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            result = make_stage_result(stage_name="gather", stage_index=0)
            write_stage_result(tmp_path, result)
            args = _make_args(workspace_dir=tmp_dir, format="json")
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_status(args)
            self.assertEqual(rc, 0)
            rows = json.loads(out.getvalue())
            self.assertIsInstance(rows, list)
            self.assertEqual(rows[0]["stage"], "gather")


# ---------------------------------------------------------------------------
# _cmd_resume
# ---------------------------------------------------------------------------


class TestCmdResume(unittest.TestCase):
    def test_returns_one_when_workspace_missing(self) -> None:
        args = _make_args(workspace_dir="/no/such/workspace", format="json")
        with patch("sys.stderr", io.StringIO()):
            rc = _cmd_resume(args)
        self.assertEqual(rc, 1)

    def test_returns_one_when_no_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            args = _make_args(workspace_dir=tmp_dir, format="json")
            with patch("sys.stderr", io.StringIO()):
                rc = _cmd_resume(args)
            self.assertEqual(rc, 1)

    def test_returns_two_when_stages_pending(self) -> None:
        from workflow.persistence import write_manifest, write_stage_result

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            manifest = make_workflow_manifest(parallel_groups=(("gather",), ("propose",)))
            write_manifest(tmp_path, manifest)
            plan = {
                "parallel_groups": [
                    {"stages": ["gather"]},
                    {"stages": ["propose"]},
                ]
            }
            (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            result = make_stage_result(
                stage_name="gather", stage_index=0, status=StageStatus.success
            )
            write_stage_result(tmp_path, result)
            args = _make_args(workspace_dir=tmp_dir, format="json")
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_resume(args)
            self.assertEqual(rc, 2)

    def test_returns_zero_when_all_stages_done(self) -> None:
        from workflow.persistence import write_manifest, write_stage_result

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            manifest = make_workflow_manifest(parallel_groups=(("gather",),))
            write_manifest(tmp_path, manifest)
            plan = {"parallel_groups": [{"stages": ["gather"]}]}
            (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            result = make_stage_result(
                stage_name="gather", stage_index=0, status=StageStatus.success
            )
            write_stage_result(tmp_path, result)
            args = _make_args(workspace_dir=tmp_dir, format="json")
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_resume(args)
            self.assertEqual(rc, 0)

    def test_falls_back_to_manifest_when_no_plan(self) -> None:
        from workflow.persistence import write_manifest, write_stage_result

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            manifest = make_workflow_manifest(parallel_groups=(("gather",),))
            write_manifest(tmp_path, manifest)
            # No plan.json — should fall back to manifest groups
            result = make_stage_result(
                stage_name="gather", stage_index=0, status=StageStatus.success
            )
            write_stage_result(tmp_path, result)
            args = _make_args(workspace_dir=tmp_dir, format="json")
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_resume(args)
            self.assertEqual(rc, 0)


# ---------------------------------------------------------------------------
# Regression: import-error handling in _cmd_list (Fix 4a)
# ---------------------------------------------------------------------------


class TestCmdListImportError(unittest.TestCase):
    """parse_workflow raising ModuleNotFoundError must surface as one CLIError,
    not silently emit per-file '(parse error)' rows across the whole catalog."""

    def test_import_error_raises_cli_error_not_parse_error_rows(self) -> None:
        """When parse_workflow raises ImportError, _cmd_list raises CLIError.

        The message must contain the missing module name and the interpreter.
        It must NOT produce any '(parse error)' rows — that masking was the bug.
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            wf_dir = tmp_path / "workflows"
            wf_dir.mkdir()
            (wf_dir / "a.yaml").write_text(_MINIMAL_YAML, encoding="utf-8")
            (wf_dir / "b.yaml").write_text(_MINIMAL_YAML, encoding="utf-8")

            err = ModuleNotFoundError("No module named 'yaml'")
            err.name = "yaml"
            args = _make_args(format="json")
            with (
                patch("os.getcwd", return_value=tmp_dir),
                patch("workflow.cli_dispatch_inspect.parse_workflow", side_effect=err),
            ):
                with self.assertRaises(CLIError) as ctx:
                    _cmd_list(args)
            msg = str(ctx.exception)
            self.assertIn("yaml", msg)
            import sys as _sys

            self.assertIn(_sys.executable, msg)

    def test_genuine_parse_error_still_yields_parse_error_row(self) -> None:
        """A WorkflowParseError on one file produces a '(parse error)' row while
        the other files list normally.  This deliberate resilience must survive."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            wf_dir = tmp_path / "workflows"
            wf_dir.mkdir()
            (wf_dir / "good.yaml").write_text(_MINIMAL_YAML, encoding="utf-8")
            (wf_dir / "broken.yaml").write_text("invalid: {{{", encoding="utf-8")

            args = _make_args(format="json")
            out = io.StringIO()
            with patch("os.getcwd", return_value=tmp_dir), patch("sys.stdout", out):
                rc = _cmd_list(args)
            self.assertEqual(rc, 0)
            rows = json.loads(out.getvalue())
            # The good file must be listed with its real name
            good_rows = [r for r in rows if r.get("name") == "test-wf"]
            self.assertEqual(len(good_rows), 1)
            # The broken file must appear as a (parse error) row
            error_rows = [r for r in rows if "parse error" in r.get("description", "")]
            self.assertEqual(len(error_rows), 1)
