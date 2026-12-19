"""Tests for workflow.cli_dispatch parameter, run-id, plan and loading helpers.

Tests for workflow.cli_dispatch — subcommand handlers and shared helpers.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from unittest.mock import patch

from core.cli_errors import CLIError
from tests.workflow_tests.helpers.cli_dispatch import _MINIMAL_YAML, _write_yaml
from tests.workflow_tests.helpers.factories import (
    make_stage_spec,
    make_workflow_definition,
    make_workflow_manifest,
)
from workflow.cli_dispatch import (
    _build_plan_json,
    _build_resolved_params,
    _confirm_execution,
    _generate_run_id,
    _load_definition,
    _load_manifest,
    _parse_params,
    _parse_workflow_safe,
    _resolve_base_dir,
)

# ---------------------------------------------------------------------------
# _parse_params
# ---------------------------------------------------------------------------


class TestParseParams(unittest.TestCase):
    def test_empty_list_returns_empty_dict(self) -> None:
        params, err = _parse_params([])
        self.assertEqual(params, {})
        self.assertIsNone(err)

    def test_valid_key_value_pairs(self) -> None:
        params, err = _parse_params(["env=prod", "team=mail"])
        self.assertEqual(params, {"env": "prod", "team": "mail"})
        self.assertIsNone(err)

    def test_value_with_equals_sign(self) -> None:
        params, err = _parse_params(["url=http://foo?x=1"])
        self.assertEqual(params["url"], "http://foo?x=1")
        self.assertIsNone(err)

    def test_invalid_format_returns_error(self) -> None:
        params, err = _parse_params(["not-a-kv-pair"])
        self.assertEqual(params, {})
        if not isinstance(err, str):
            self.fail(f"expected str error, got {err!r}")
        self.assertIn("key=value", err)

    def test_invalid_entry_error_includes_value(self) -> None:
        _, err = _parse_params(["badformat"])
        if not isinstance(err, str):
            self.fail(f"expected str error, got {err!r}")
        self.assertIn("badformat", err)


# ---------------------------------------------------------------------------
# _generate_run_id
# ---------------------------------------------------------------------------


class TestGenerateRunId(unittest.TestCase):
    def test_contains_workflow_name(self) -> None:
        run_id = _generate_run_id("my-workflow")
        self.assertIn("my-workflow", run_id)

    def test_is_string(self) -> None:
        run_id = _generate_run_id("wf")
        self.assertIsInstance(run_id, str)

    def test_ids_are_unique(self) -> None:
        ids = {_generate_run_id("wf") for _ in range(5)}
        self.assertGreater(len(ids), 1)

    def test_contains_date_part(self) -> None:
        run_id = _generate_run_id("wf")
        parts = run_id.split("-")
        self.assertGreaterEqual(len(parts), 3)


# ---------------------------------------------------------------------------
# _build_plan_json
# ---------------------------------------------------------------------------


class TestBuildPlanJson(unittest.TestCase):
    def test_contains_workflow_name(self) -> None:
        manifest = make_workflow_manifest()
        plan = _build_plan_json("my-wf", "run-001", manifest)
        self.assertEqual(plan["workflow_name"], "my-wf")

    def test_contains_run_id(self) -> None:
        manifest = make_workflow_manifest()
        plan = _build_plan_json("wf", "run-abc", manifest)
        self.assertEqual(plan["run_id"], "run-abc")

    def test_total_stages_matches_manifest(self) -> None:
        from workflow.compiler import compile_workflow

        stages = (
            make_stage_spec(name="a"),
            make_stage_spec(name="b"),
        )
        wf = make_workflow_definition(stages=stages)
        manifest = compile_workflow(wf)
        plan = _build_plan_json("wf", "run-1", manifest)
        self.assertEqual(plan["total_stages"], 2)

    def test_parallel_groups_included(self) -> None:
        manifest = make_workflow_manifest()
        plan = _build_plan_json("wf", "run-1", manifest)
        self.assertIn("parallel_groups", plan)
        self.assertIsInstance(plan["parallel_groups"], list)

    def test_stage_details_has_kind(self) -> None:
        manifest = make_workflow_manifest()
        plan = _build_plan_json("wf", "run-1", manifest)
        for _name, detail in plan["stage_details"].items():
            self.assertIn("kind", detail)
            self.assertIn("agent_role", detail)


# ---------------------------------------------------------------------------
# _resolve_base_dir
# ---------------------------------------------------------------------------


class TestResolveBaseDir(unittest.TestCase):
    def test_override_takes_priority(self) -> None:
        defn = make_workflow_definition()
        result = _resolve_base_dir("/my/override", defn, {})
        self.assertEqual(result, "/my/override")

    def test_falls_back_to_tempdir_when_no_workspace(self) -> None:
        defn = make_workflow_definition()
        import tempfile as _tf

        result = _resolve_base_dir(None, defn, {})
        self.assertEqual(result, _tf.gettempdir())

    def test_uses_workspace_dir_from_definition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            defn = make_workflow_definition(workspace_dir=f"{tmp_dir}/runs/run-001")
            result = _resolve_base_dir(None, defn, {})
            self.assertIn(tmp_dir, result)


# ---------------------------------------------------------------------------
# _confirm_execution
# ---------------------------------------------------------------------------


class TestConfirmExecution(unittest.TestCase):
    def test_non_interactive_stdin_returns_true(self) -> None:
        with patch("sys.stdin") as mock_stdin, patch("sys.stderr", io.StringIO()):
            mock_stdin.isatty.return_value = False
            result = _confirm_execution("test-wf", 3)
        self.assertTrue(result)

    def test_tty_with_y_response_returns_true(self) -> None:
        with (
            patch("sys.stdin") as mock_stdin,
            patch("builtins.input", return_value="y"),
            patch("sys.stderr", io.StringIO()),
        ):
            mock_stdin.isatty.return_value = True
            result = _confirm_execution("test-wf", 3)
        self.assertTrue(result)

    def test_tty_with_n_response_returns_false(self) -> None:
        with (
            patch("sys.stdin") as mock_stdin,
            patch("builtins.input", return_value="n"),
            patch("sys.stderr", io.StringIO()),
        ):
            mock_stdin.isatty.return_value = True
            result = _confirm_execution("test-wf", 3)
        self.assertFalse(result)

    def test_tty_with_yes_response_returns_true(self) -> None:
        with (
            patch("sys.stdin") as mock_stdin,
            patch("builtins.input", return_value="yes"),
            patch("sys.stderr", io.StringIO()),
        ):
            mock_stdin.isatty.return_value = True
            result = _confirm_execution("test-wf", 3)
        self.assertTrue(result)


# ---------------------------------------------------------------------------
# _load_definition
# ---------------------------------------------------------------------------


class TestLoadDefinition(unittest.TestCase):
    def test_valid_yaml_returns_definition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            defn = _load_definition(path)
            self.assertEqual(defn.name, "test-wf")

    def test_missing_file_raises_system_exit(self) -> None:
        with self.assertRaises(CLIError):
            _load_definition("/nonexistent/path/wf.yaml")

    def test_invalid_yaml_raises_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, "invalid: yaml: {{{")
            with self.assertRaises(CLIError):
                _load_definition(path)


# ---------------------------------------------------------------------------
# _load_manifest
# ---------------------------------------------------------------------------


class TestLoadManifest(unittest.TestCase):
    def test_valid_yaml_returns_defn_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            defn, manifest = _load_manifest(path)
            self.assertEqual(defn.name, "test-wf")
            self.assertGreater(len(manifest.parallel_groups), 0)

    def test_missing_file_raises_system_exit(self) -> None:
        with self.assertRaises(CLIError):
            _load_manifest("/no/such/wf.yaml")


# ---------------------------------------------------------------------------
# _build_resolved_params
# ---------------------------------------------------------------------------


class TestBuildResolvedParams(unittest.TestCase):
    def test_cli_params_override_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            params = _build_resolved_params(path, {"work_dir": "/custom"})
            self.assertEqual(params["work_dir"], "/custom")

    def test_work_dir_defaults_to_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            params = _build_resolved_params(path, {})
            self.assertIn("work_dir", params)
            self.assertTrue(params["work_dir"].endswith("out"))


# ---------------------------------------------------------------------------
# _parse_workflow_safe — shared import-error helper (Fix 3)
# ---------------------------------------------------------------------------


class TestParseWorkflowSafe(unittest.TestCase):
    """_parse_workflow_safe must surface a friendly CLIError on import failure."""

    def test_raises_cli_error_on_import_error(self) -> None:
        """ModuleNotFoundError from parse_workflow becomes a CLIError with module name and interpreter."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            err = ModuleNotFoundError("No module named 'yaml'")
            err.name = "yaml"
            with patch("workflow.cli_dispatch.parse_workflow", side_effect=err):
                with self.assertRaises(CLIError) as ctx:
                    _parse_workflow_safe(path)
            msg = str(ctx.exception)
            self.assertIn("yaml", msg)
            import sys as _sys

            self.assertIn(_sys.executable, msg)

    def test_raises_cli_error_on_parse_error(self) -> None:
        """WorkflowParseError becomes a CLIError (parse content errors still surface)."""
        from workflow.parser import WorkflowParseError

        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            with patch(
                "workflow.cli_dispatch.parse_workflow", side_effect=WorkflowParseError("bad yaml")
            ):
                with self.assertRaises(CLIError):
                    _parse_workflow_safe(path)

    def test_returns_definition_on_success(self) -> None:
        """On a valid workflow, _parse_workflow_safe returns the definition."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            defn = _parse_workflow_safe(path)
            self.assertEqual(defn.name, "test-wf")


# ---------------------------------------------------------------------------
# Regression: _build_resolved_params surfaces CLIError on missing dep (Fix 4c)
# ---------------------------------------------------------------------------


class TestBuildResolvedParamsImportError(unittest.TestCase):
    """_build_resolved_params must raise CLIError (not raw ModuleNotFoundError)
    when parse_workflow raises ImportError — the fix routes it through _parse_workflow_safe."""

    def test_raises_cli_error_on_missing_dep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            err = ModuleNotFoundError("No module named 'yaml'")
            err.name = "yaml"
            with patch("workflow.cli_dispatch.parse_workflow", side_effect=err):
                with self.assertRaises(CLIError) as ctx:
                    _build_resolved_params(path, {})
            msg = str(ctx.exception)
            self.assertIn("yaml", msg)
            import sys as _sys

            self.assertIn(_sys.executable, msg)

    def test_does_not_raise_raw_module_not_found_error(self) -> None:
        """Ensure the caller never sees a raw ModuleNotFoundError from this path."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = _write_yaml(tmp_dir, _MINIMAL_YAML)
            err = ModuleNotFoundError("No module named 'yaml'")
            err.name = "yaml"
            with patch("workflow.cli_dispatch.parse_workflow", side_effect=err):
                try:
                    _build_resolved_params(path, {})
                except CLIError:
                    pass  # expected
                except ModuleNotFoundError:
                    self.fail("_build_resolved_params leaked a raw ModuleNotFoundError")
