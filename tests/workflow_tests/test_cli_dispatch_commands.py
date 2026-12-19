"""Tests for the workflow.cli_dispatch parse/lint/validate/init/run handlers.

Tests for workflow.cli_dispatch — subcommand handlers and shared helpers.
"""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.workflow_tests.helpers.cli_dispatch import _MINIMAL_YAML, _write_yaml
from tests.workflow_tests.helpers.factories import make_cli_args as _make_args
from workflow.cli_dispatch import (
    _cmd_init_workspace,
    _cmd_lint,
    _cmd_parse,
    _cmd_run,
    _cmd_validate_fragment,
)
from workflow.cli_dispatch_gate import _cmd_snapshot_dirty

# ---------------------------------------------------------------------------
# _cmd_parse
# ---------------------------------------------------------------------------


class TestCmdParse(unittest.TestCase):
    def test_returns_zero_on_valid_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(path=path, format="json")
            with patch("sys.stdout", io.StringIO()):
                rc = _cmd_parse(args)
            self.assertEqual(rc, 0)

    def test_outputs_workflow_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(path=path, format="json")
            out = io.StringIO()
            with patch("sys.stdout", out):
                _cmd_parse(args)
            output = out.getvalue()
            self.assertIn("test-wf", output)

    def test_returns_one_when_file_missing(self) -> None:
        args = _make_args(path="/no/such/file.yaml", format="json")
        with patch("sys.stderr", io.StringIO()):
            rc = _cmd_parse(args)
        self.assertEqual(rc, 1)

    def test_table_format_emits_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(path=path, format="table")
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_parse(args)
            self.assertEqual(rc, 0)
            self.assertIn("name", out.getvalue())


# ---------------------------------------------------------------------------
# _cmd_lint
# ---------------------------------------------------------------------------


class TestCmdLint(unittest.TestCase):
    def test_returns_zero_on_valid_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(file=path, format="json", strict=False)
            with patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
                rc = _cmd_lint(args)
            self.assertEqual(rc, 0)

    def test_returns_one_when_file_missing(self) -> None:
        args = _make_args(file="/no/such/file.yaml", format="json", strict=False)
        with patch("sys.stderr", io.StringIO()):
            rc = _cmd_lint(args)
        self.assertEqual(rc, 1)

    def test_outputs_valid_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(file=path, format="json", strict=False)
            out = io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
                _cmd_lint(args)
            data = json.loads(out.getvalue())
            self.assertIn("valid", data)
            self.assertTrue(data["valid"])

    def test_strict_mode_on_clean_workflow_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(file=path, format="json", strict=True)
            with patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
                rc = _cmd_lint(args)
            self.assertEqual(rc, 0)


# ---------------------------------------------------------------------------
# _cmd_validate_fragment
# ---------------------------------------------------------------------------


class TestCmdValidateFragment(unittest.TestCase):
    def test_returns_one_when_file_missing(self) -> None:
        args = _make_args(file="/no/such/fragment.yaml", format="json", strict=False)
        out = io.StringIO()
        with patch("sys.stdout", out):
            rc = _cmd_validate_fragment(args)
        self.assertEqual(rc, 1)
        data = json.loads(out.getvalue())
        self.assertFalse(data["valid"])

    def test_valid_fragment_returns_zero(self) -> None:
        fragment_yaml = """\
fragment: true
stages:
  - name: frag-gather
    kind: gather
    description: "Fragment gather"
    agent:
      role: researcher
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, fragment_yaml, name="frag.yaml")
            args = _make_args(file=path, format="json", strict=False)
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_validate_fragment(args)
            self.assertEqual(rc, 0)
            data = json.loads(out.getvalue())
            self.assertTrue(data["valid"])

    def test_fragment_with_dangling_deps_strict_fails(self) -> None:
        fragment_yaml = """\
fragment: true
stages:
  - name: frag-b
    kind: propose
    description: "Needs A"
    depends_on: [frag-a]
    agent:
      role: researcher
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, fragment_yaml, name="frag.yaml")
            args = _make_args(file=path, format="json", strict=True)
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_validate_fragment(args)
            self.assertEqual(rc, 1)

    def test_fragment_with_dangling_deps_non_strict_passes(self) -> None:
        fragment_yaml = """\
fragment: true
stages:
  - name: frag-b
    kind: propose
    description: "Needs external A"
    depends_on: [external-stage]
    agent:
      role: researcher
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, fragment_yaml, name="frag.yaml")
            args = _make_args(file=path, format="json", strict=False)
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_validate_fragment(args)
            self.assertEqual(rc, 0)

    def test_fragment_output_includes_stage_count(self) -> None:
        fragment_yaml = """\
fragment: true
stages:
  - name: s1
    kind: gather
    description: "Stage 1"
    agent:
      role: researcher
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, fragment_yaml, name="frag.yaml")
            args = _make_args(file=path, format="json", strict=False)
            out = io.StringIO()
            with patch("sys.stdout", out):
                _cmd_validate_fragment(args)
            data = json.loads(out.getvalue())
            self.assertEqual(data["stage_count"], 1)


# ---------------------------------------------------------------------------
# _cmd_init_workspace
# ---------------------------------------------------------------------------


class TestCmdInitWorkspace(unittest.TestCase):
    def test_returns_zero_and_prints_workspace_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                run_id="run-001",
                base_dir=tmp_dir,
                format="json",
            )
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_init_workspace(args)
            self.assertEqual(rc, 0)
            printed = out.getvalue().strip()
            self.assertTrue(Path(printed).is_dir())

    def test_creates_manifest_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                run_id="run-002",
                base_dir=tmp_dir,
                format="json",
            )
            out = io.StringIO()
            with patch("sys.stdout", out):
                _cmd_init_workspace(args)
            workspace = Path(out.getvalue().strip())
            self.assertTrue((workspace / "manifest.json").exists())

    def test_creates_plan_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                run_id="run-003",
                base_dir=tmp_dir,
                format="json",
            )
            out = io.StringIO()
            with patch("sys.stdout", out):
                _cmd_init_workspace(args)
            workspace = Path(out.getvalue().strip())
            self.assertTrue((workspace / "plan.json").exists())

    def test_returns_one_when_file_missing(self) -> None:
        args = _make_args(
            path="/no/such/wf.yaml",
            params=[],
            run_id=None,
            base_dir="",
            format="json",
        )
        with patch("sys.stderr", io.StringIO()):
            rc = _cmd_init_workspace(args)
        self.assertEqual(rc, 1)

    def test_invalid_params_returns_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=["badparam"],
                run_id=None,
                base_dir=tmp_dir,
                format="json",
            )
            with patch("sys.stderr", io.StringIO()):
                rc = _cmd_init_workspace(args)
        self.assertEqual(rc, 1)

    def test_auto_generates_run_id_when_not_provided(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                run_id="",
                base_dir=tmp_dir,
                format="json",
            )
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = _cmd_init_workspace(args)
            self.assertEqual(rc, 0)
            # Workspace should exist even with auto-generated run_id
            printed = out.getvalue().strip()
            self.assertTrue(Path(printed).is_dir())


# ---------------------------------------------------------------------------
# _cmd_run — dry-run path
# ---------------------------------------------------------------------------


class TestCmdRunDryRun(unittest.TestCase):
    def test_dry_run_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                execute=False,
                workspace=tmp_dir,
                run_id=None,
                format="json",
            )
            out = io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
                rc = _cmd_run(args)
            self.assertEqual(rc, 0)

    def test_dry_run_output_has_run_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                execute=False,
                workspace=tmp_dir,
                run_id=None,
                format="json",
            )
            out = io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
                _cmd_run(args)
            # Output contains multiple JSON objects; parse the first one
            decoder = json.JSONDecoder()
            output = out.getvalue()
            start = output.find("{")
            data, _ = decoder.raw_decode(output, start)
            self.assertIn("run_id", data)

    def test_dry_run_reports_dry_run_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                execute=False,
                workspace=tmp_dir,
                run_id=None,
                format="json",
            )
            out = io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
                _cmd_run(args)
            # Output contains multiple JSON objects; parse the first one
            decoder = json.JSONDecoder()
            output = out.getvalue()
            start = output.find("{")
            data, _ = decoder.raw_decode(output, start)
            self.assertTrue(data["dry_run"])

    def test_returns_one_when_file_missing(self) -> None:
        args = _make_args(
            path="/no/such.yaml",
            params=[],
            execute=False,
            workspace=None,
            run_id=None,
            format="json",
        )
        with patch("sys.stderr", io.StringIO()):
            rc = _cmd_run(args)
        self.assertEqual(rc, 1)

    def test_invalid_params_returns_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=["bad-param-no-equals"],
                execute=False,
                workspace=tmp_dir,
                run_id=None,
                format="json",
            )
            with patch("sys.stderr", io.StringIO()):
                rc = _cmd_run(args)
        self.assertEqual(rc, 1)

    def test_execute_with_non_interactive_stdin_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                execute=True,
                workspace=tmp_dir,
                run_id="run-xyz",
                format="json",
            )
            out = io.StringIO()
            err = io.StringIO()
            with (
                patch("sys.stdout", out),
                patch("sys.stderr", err),
                patch("sys.stdin") as mock_stdin,
            ):
                mock_stdin.isatty.return_value = False
                rc = _cmd_run(args)
            self.assertIn(rc, (0, 2))

    def test_execute_aborted_when_user_says_no(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            args = _make_args(
                path=path,
                params=[],
                execute=True,
                workspace=tmp_dir,
                run_id=None,
                format="json",
            )
            with (
                patch("sys.stderr", io.StringIO()),
                patch("sys.stdin") as mock_stdin,
                patch("builtins.input", return_value="n"),
            ):
                mock_stdin.isatty.return_value = True
                rc = _cmd_run(args)
            self.assertEqual(rc, 1)


class TestCmdSnapshotDirtyCallOrder(unittest.TestCase):
    """HEAD must be captured before the dirty-path status snapshot.

    In the shared checkout another session can commit an unlisted edit
    between the two git calls. Capturing HEAD first guarantees that commit
    lands after the recorded baseline_head, so check-unlisted's
    committed_since walk (which looks at commits strictly after
    baseline_head) is able to see it. Capturing HEAD second would instead
    bake the post-commit sha into the baseline itself, making that same
    commit invisible to both the dirty-path comparison and committed_since.
    """

    def test_head_commit_called_before_snapshot_dirty(self) -> None:
        calls: list[str] = []

        def fake_head_commit(_repo: object) -> str:
            calls.append("head_commit")
            return "a" * 40

        def fake_snapshot_dirty(_repo: object) -> dict:
            calls.append("snapshot_dirty")
            return {}

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = str(Path(tmp_dir) / "baseline.json")
            with (
                patch("workflow.worktree_gate.head_commit", side_effect=fake_head_commit),
                patch("workflow.worktree_gate.snapshot_dirty", side_effect=fake_snapshot_dirty),
            ):
                rc = _cmd_snapshot_dirty(argparse.Namespace(out=out_path))
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["head_commit", "snapshot_dirty"])

    def test_head_captured_before_a_mid_window_commit_is_still_after_baseline(self) -> None:
        """Sad path: simulate the race directly. If a commit landed between
        the two calls, the fake snapshot_dirty mutates a shared 'head at
        snapshot time' marker; head_commit must have already run and its
        return value must predate that marker, proving the recorded
        baseline_head could not have absorbed the mid-window commit."""
        order: list[str] = []
        head_snapshot_during_race = {}

        def fake_head_commit(_repo: object) -> str:
            order.append("head_commit")
            return "before-race-commit"

        def fake_snapshot_dirty(_repo: object) -> dict:
            order.append("snapshot_dirty")
            # A commit from another session lands in this window.
            head_snapshot_during_race["head_after_race_commit"] = "after-race-commit"
            return {}

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = str(Path(tmp_dir) / "baseline.json")
            with (
                patch("workflow.worktree_gate.head_commit", side_effect=fake_head_commit),
                patch("workflow.worktree_gate.snapshot_dirty", side_effect=fake_snapshot_dirty),
            ):
                rc = _cmd_snapshot_dirty(argparse.Namespace(out=out_path))
            self.assertEqual(rc, 0)
            recorded = json.loads(Path(out_path).read_text())
            # The recorded head is the pre-race value: the mid-window commit
            # therefore lands strictly after baseline_head and committed_since
            # will walk it, instead of being silently absorbed into the
            # baseline the way a snapshot-then-head order would allow.
            self.assertEqual(recorded["head"], "before-race-commit")
            self.assertNotEqual(
                recorded["head"], head_snapshot_during_race["head_after_race_commit"]
            )
            self.assertEqual(order, ["head_commit", "snapshot_dirty"])
