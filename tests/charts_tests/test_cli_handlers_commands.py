"""Tests for charts/cli.py handler layer: render, grid, reshape, main dispatch.

Covers:
  - _handle_render: happy path + OutputWriter injection
  - _handle_grid: happy path + OutputWriter injection
  - _handle_reshape: happy path + OutputWriter injection (json & yaml)
  - main() subcommand dispatch
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# _handle_render — happy path + OutputWriter injection
# ---------------------------------------------------------------------------


class TestHandleRender(unittest.TestCase):
    def _make_args(
        self, input_path="input.json", output_path="out.png", theme="dark", dpi=None, svg=False
    ):
        args = MagicMock()
        args.input_path = input_path
        args.output_path = output_path
        args.theme = theme
        args.dpi = dpi
        args.svg = svg
        return args

    def test_happy_path_calls_render_chart_and_prints_path(self):
        """_handle_render calls render_chart and prints the path via OutputWriter."""
        from charts.cli import _handle_render

        captured = []
        mock_writer = MagicMock()
        mock_writer.print.side_effect = lambda s: captured.append(s)

        spec = MagicMock()
        fake_path = Path("/tmp/out.png")  # nosec B108 - test string only

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.cli._read_text", return_value='{"title":"T","x_field":"ts","series":[]}'),
            patch("charts.reshape.json_to_spec", return_value=spec),
            patch("charts.renderer.render_chart", return_value=fake_path) as mock_render,
        ):
            result = _handle_render(self._make_args(), writer=mock_writer)

        self.assertEqual(result, 0)
        mock_render.assert_called_once()
        mock_writer.print.assert_called_once_with(str(fake_path))

    def test_output_flows_through_writer_not_bare_print(self):
        """Verifies OutputWriter.print is called, not bare builtin print."""
        from charts.cli import _handle_render

        mock_writer = MagicMock()
        spec = MagicMock()
        fake_path = Path("/tmp/chart.png")  # nosec B108 - test string only

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.cli._read_text", return_value="{}"),
            patch("charts.reshape.json_to_spec", return_value=spec),
            patch("charts.renderer.render_chart", return_value=fake_path),
            patch("builtins.print") as mock_print,
        ):
            _handle_render(self._make_args(), writer=mock_writer)

        mock_writer.print.assert_called_once_with("/tmp/chart.png")  # nosec B108 - test string only
        # bare print should NOT have been called for the path output
        # (it may still be called for error paths, but not the success path)
        path_calls = [c for c in mock_print.call_args_list if "/tmp/chart.png" in str(c)]  # nosec B108 - test string only
        self.assertEqual(len(path_calls), 0)

    def test_default_writer_created_when_none(self):
        """When no writer passed, _handle_render creates its own OutputWriter."""
        from charts.cli import _handle_render

        spec = MagicMock()
        fake_path = Path("/tmp/out.png")  # nosec B108 - test string only

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.cli._read_text", return_value="{}"),
            patch("charts.reshape.json_to_spec", return_value=spec),
            patch("charts.renderer.render_chart", return_value=fake_path),
            patch("charts.cli.OutputWriter") as mock_ow_cls,
        ):
            mock_ow_cls.return_value = MagicMock()
            _handle_render(self._make_args(), writer=None)

        mock_ow_cls.assert_called_once()

    def test_svg_flag_changes_output_extension(self):
        """When --svg is set and output doesn't end in .svg, extension is changed."""
        from charts.cli import _handle_render

        mock_writer = MagicMock()
        spec = MagicMock()
        fake_path = Path("/tmp/out.svg")  # nosec B108 - test string only

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.cli._read_text", return_value="{}"),
            patch("charts.reshape.json_to_spec", return_value=spec),
            patch("charts.renderer.render_chart", return_value=fake_path) as mock_render,
        ):
            _handle_render(self._make_args(output_path="out.png", svg=True), writer=mock_writer)

        # render_chart should have been called with .svg path
        called_output = mock_render.call_args[0][1]
        self.assertTrue(called_output.endswith(".svg"), called_output)


# ---------------------------------------------------------------------------
# _handle_grid — happy path + OutputWriter injection
# ---------------------------------------------------------------------------


class TestHandleGrid(unittest.TestCase):
    def _make_args(self, config_path="grid.yaml", output_path=None, theme=None, svg=False):
        args = MagicMock()
        args.config_path = config_path
        args.output_path = output_path
        args.theme = theme
        args.svg = svg
        return args

    def _make_grid_cfg(self):
        from charts.config import GridConfig, PanelConfig

        return GridConfig(
            title="Grid",
            output="/tmp/grid_out.png",  # nosec B108 - test string only
            rows=1,
            cols=1,
            panels=[PanelConfig(input="panel.json", row=0, col=0)],
            theme="dark",
            dpi=150,
            width_px=1200,
            height_px=400,
        )

    def test_happy_path_calls_render_grid_and_prints_path(self):
        """_handle_grid calls render_grid and prints the path via OutputWriter."""
        from charts.cli import _handle_grid

        mock_writer = MagicMock()
        cfg = self._make_grid_cfg()
        fake_path = Path("/tmp/grid_out.png")  # nosec B108 - test string only
        spec = MagicMock()

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.config.load_grid_config", return_value=cfg),
            patch("charts.cli._load_panel_specs", return_value=[spec]),
            patch("charts.renderer.render_grid", return_value=fake_path) as mock_render,
        ):
            result = _handle_grid(self._make_args(), writer=mock_writer)

        self.assertEqual(result, 0)
        mock_render.assert_called_once()
        mock_writer.print.assert_called_once_with(str(fake_path))

    def test_output_flows_through_writer_not_bare_print(self):
        """Verifies OutputWriter.print is called for the path, not bare print."""
        from charts.cli import _handle_grid

        mock_writer = MagicMock()
        cfg = self._make_grid_cfg()
        fake_path = Path("/tmp/grid.png")  # nosec B108 - test string only
        spec = MagicMock()

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.config.load_grid_config", return_value=cfg),
            patch("charts.cli._load_panel_specs", return_value=[spec]),
            patch("charts.renderer.render_grid", return_value=fake_path),
            patch("builtins.print") as mock_print,
        ):
            _handle_grid(self._make_args(), writer=mock_writer)

        mock_writer.print.assert_called_once_with("/tmp/grid.png")  # nosec B108 - test string only
        path_calls = [c for c in mock_print.call_args_list if "/tmp/grid.png" in str(c)]  # nosec B108 - test string only
        self.assertEqual(len(path_calls), 0)

    def test_default_writer_created_when_none(self):
        """When no writer passed, _handle_grid creates its own OutputWriter."""
        from charts.cli import _handle_grid

        cfg = self._make_grid_cfg()
        fake_path = Path("/tmp/grid.png")  # nosec B108 - test string only
        spec = MagicMock()

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.config.load_grid_config", return_value=cfg),
            patch("charts.cli._load_panel_specs", return_value=[spec]),
            patch("charts.renderer.render_grid", return_value=fake_path),
            patch("charts.cli.OutputWriter") as mock_ow_cls,
        ):
            mock_ow_cls.return_value = MagicMock()
            _handle_grid(self._make_args(), writer=None)

        mock_ow_cls.assert_called_once()


# ---------------------------------------------------------------------------
# _handle_reshape — happy path + OutputWriter injection
# ---------------------------------------------------------------------------


class TestHandleReshape(unittest.TestCase):
    def _make_args(
        self, input_path="-", x_field="ts", y_field="val", group_by=None, title="Chart", fmt="json"
    ):
        args = MagicMock()
        args.input_path = input_path
        args.x_field = x_field
        args.y_field = y_field
        args.group_by = group_by
        args.title = title
        args.fmt = fmt
        return args

    def _make_rows_json(self, rows=None):
        if rows is None:
            rows = [{"ts": "2024-01-01", "val": 10.0}]
        return json.dumps(rows)

    def test_happy_path_json_output_calls_print_data(self):
        """_handle_reshape (json) calls OutputWriter.print_data with shaped data."""
        from charts.cli import _handle_reshape

        mock_writer = MagicMock()
        rows_json = self._make_rows_json()

        with patch("charts.cli._read_text", return_value=rows_json):
            result = _handle_reshape(self._make_args(fmt="json"), writer=mock_writer)

        self.assertEqual(result, 0)
        mock_writer.print_data.assert_called_once()
        data_arg = mock_writer.print_data.call_args[0][0]
        self.assertEqual(data_arg["title"], "Chart")
        self.assertEqual(data_arg["x_field"], "ts")
        self.assertIn("series", data_arg)
        self.assertEqual(len(data_arg["series"]), 1)

    def test_happy_path_yaml_format_uses_yaml_output_format(self):
        """_handle_reshape with --format yaml constructs OutputWriter with YAML format."""
        from charts.cli import _handle_reshape

        mock_writer = MagicMock()
        rows_json = self._make_rows_json()

        with patch("charts.cli._read_text", return_value=rows_json):
            result = _handle_reshape(self._make_args(fmt="yaml"), writer=mock_writer)

        self.assertEqual(result, 0)
        mock_writer.print_data.assert_called_once()

    def test_default_writer_uses_correct_format_for_yaml(self):
        """When no writer provided and fmt=yaml, OutputWriter is constructed with YAML."""
        from charts.cli import _handle_reshape
        from core.cli_output import OutputFormat

        rows_json = self._make_rows_json()

        with (
            patch("charts.cli._read_text", return_value=rows_json),
            patch("charts.cli.OutputWriter") as mock_ow_cls,
            patch("charts.cli.OutputConfig") as mock_oc_cls,
        ):
            mock_ow_cls.return_value = MagicMock()
            _handle_reshape(self._make_args(fmt="yaml"), writer=None)

        # OutputConfig should have been called with format=OutputFormat.YAML
        mock_oc_cls.assert_called_once()
        oc_call_kwargs = mock_oc_cls.call_args[1]
        self.assertEqual(oc_call_kwargs.get("format"), OutputFormat.YAML)

    def test_default_writer_uses_correct_format_for_json(self):
        """When no writer provided and fmt=json, OutputWriter uses JSON format."""
        from charts.cli import _handle_reshape
        from core.cli_output import OutputFormat

        rows_json = self._make_rows_json()

        with (
            patch("charts.cli._read_text", return_value=rows_json),
            patch("charts.cli.OutputWriter") as mock_ow_cls,
            patch("charts.cli.OutputConfig") as mock_oc_cls,
        ):
            mock_ow_cls.return_value = MagicMock()
            _handle_reshape(self._make_args(fmt="json"), writer=None)

        mock_oc_cls.assert_called_once()
        oc_call_kwargs = mock_oc_cls.call_args[1]
        self.assertEqual(oc_call_kwargs.get("format"), OutputFormat.JSON)

    def test_group_by_splits_into_multiple_series(self):
        """Rows with different group_by values create separate series."""
        from charts.cli import _handle_reshape

        rows = [
            {"ts": "2024-01-01", "val": 1.0, "region": "us"},
            {"ts": "2024-01-02", "val": 2.0, "region": "eu"},
        ]
        mock_writer = MagicMock()

        with patch("charts.cli._read_text", return_value=json.dumps(rows)):
            _handle_reshape(
                self._make_args(group_by="region"),
                writer=mock_writer,
            )

        data = mock_writer.print_data.call_args[0][0]
        series_names = {s["name"] for s in data["series"]}
        self.assertIn("us", series_names)
        self.assertIn("eu", series_names)

    def test_output_flows_through_writer_print_data(self):
        """print_data is called on the writer — verifies OutputWriter injection."""
        from charts.cli import _handle_reshape

        mock_writer = MagicMock()
        rows_json = self._make_rows_json()

        with (
            patch("charts.cli._read_text", return_value=rows_json),
            patch("builtins.print") as mock_builtin_print,
        ):
            _handle_reshape(self._make_args(), writer=mock_writer)

        mock_writer.print_data.assert_called_once()
        # The path/data output must NOT go through bare print
        self.assertEqual(mock_builtin_print.call_count, 0)


# ---------------------------------------------------------------------------
# main() dispatch integration smoke tests
# ---------------------------------------------------------------------------


class TestMainDispatch(unittest.TestCase):
    def test_no_command_prints_help_and_returns_zero(self):
        """main() with no subcommand prints help and returns 0 (rule A7)."""
        from charts.cli import main

        with patch("argparse.ArgumentParser.print_help"):
            result = main([])
        self.assertEqual(result, 0)

    def test_reshape_dispatch_end_to_end(self):
        """main(['reshape', ...]) reaches _handle_reshape and returns 0."""
        from charts.cli import main

        rows = [{"ts": "2024-01-01", "val": 5.0}]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(rows, f)
            fpath = f.name

        try:
            captured = io.StringIO()
            with patch("sys.stdout", captured):
                result = main(
                    [
                        "reshape",
                        "--input",
                        fpath,
                        "--x",
                        "ts",
                        "--y",
                        "val",
                        "--title",
                        "Smoke",
                        "--format",
                        "json",
                    ]
                )
        finally:
            Path(fpath).unlink(missing_ok=True)

        self.assertEqual(result, 0)
        output = captured.getvalue()
        self.assertIn("Smoke", output)

    def test_leading_separator_is_optional(self):
        """A post-subcommand '--' — the shape workflow.compiler._build_cli_command
        actually emits (subcommand, then '--', then flags) — and its absence
        must dispatch identically. Regression test for CLIApp's optional-
        separator normalization not being applied in main()."""
        from charts.cli import main

        rows = [{"ts": "2024-01-01", "val": 5.0}]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(rows, f)
            fpath = f.name

        try:
            flags = ["--input", fpath, "--x", "ts", "--y", "val", "--format", "json"]

            captured_with_sep = io.StringIO()
            with patch("sys.stdout", captured_with_sep):
                result_with_sep = main(["reshape", "--"] + flags)

            captured_without_sep = io.StringIO()
            with patch("sys.stdout", captured_without_sep):
                result_without_sep = main(["reshape"] + flags)
        finally:
            Path(fpath).unlink(missing_ok=True)

        self.assertEqual(result_with_sep, 0)
        self.assertEqual(result_with_sep, result_without_sep)
        self.assertEqual(captured_with_sep.getvalue(), captured_without_sep.getvalue())

    def test_render_dispatch_clierror_exits(self):
        """main(['render', ...]) raises SystemExit when _require_matplotlib raises CLIError."""
        from charts.cli import main
        from core.cli_errors import CLIError, ExitCode

        with (
            patch(
                "charts.cli._require_matplotlib",
                side_effect=CLIError("no matplotlib", ExitCode.ERROR),
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            main(["render", "--input", "f.json", "--output", "out.png"])

        self.assertEqual(ctx.exception.code, ExitCode.ERROR)


if __name__ == "__main__":
    unittest.main()
