"""Tests for charts/cli.py _handle_grid / _handle_reshape sad paths."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.fixtures import TempDirMixin, capture_stderr

# ---------------------------------------------------------------------------
# _handle_grid / _handle_reshape — sad paths
# ---------------------------------------------------------------------------


class TestHandleGridSad(TempDirMixin, unittest.TestCase):
    def _make_args(self):
        args = MagicMock()
        args.config_path = "grid.yaml"
        args.output_path = None
        args.theme = None
        args.svg = False
        return args

    def _make_grid_cfg(self, panel_input="panel.json"):
        from charts.config import GridConfig, PanelConfig

        return GridConfig(
            title="Grid",
            output="grid_out.png",
            rows=1,
            cols=1,
            panels=[PanelConfig(input=panel_input, row=0, col=0)],
            theme="dark",
            dpi=150,
            width_px=1200,
            height_px=400,
        )

    def test_handle_grid_render_value_error_exits_1_with_message(self):
        from charts.cli import _handle_grid

        mock_writer = MagicMock()
        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.config.load_grid_config", return_value=self._make_grid_cfg()),
            patch("charts.cli._load_panel_specs", return_value=[MagicMock()]),
            patch("charts.renderer.render_grid", side_effect=ValueError("bad grid")),
            capture_stderr() as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            _handle_grid(self._make_args(), writer=mock_writer)

        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(err.getvalue(), "error: bad grid\n")
        mock_writer.print.assert_not_called()

    def test_handle_grid_missing_panel_input_exits_1_naming_panel(self):
        from charts.cli import _handle_grid

        missing = str(Path(self.tmpdir) / "absent.json")
        mock_writer = MagicMock()
        with (
            patch("charts.cli._require_matplotlib"),
            patch(
                "charts.config.load_grid_config",
                return_value=self._make_grid_cfg(panel_input=missing),
            ),
            patch("charts.renderer.render_grid") as mock_render,
            capture_stderr() as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            _handle_grid(self._make_args(), writer=mock_writer)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("error: panel[0]:", err.getvalue())
        mock_render.assert_not_called()
        mock_writer.print.assert_not_called()

    def test_handle_grid_invalid_panel_json_exits_1_naming_panel(self):
        from charts.cli import _handle_grid

        panel = Path(self.tmpdir) / "panel.json"
        panel.write_text("{not json")
        mock_writer = MagicMock()
        with (
            patch("charts.cli._require_matplotlib"),
            patch(
                "charts.config.load_grid_config",
                return_value=self._make_grid_cfg(panel_input=str(panel)),
            ),
            patch("charts.renderer.render_grid") as mock_render,
            capture_stderr() as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            _handle_grid(self._make_args(), writer=mock_writer)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("error: panel[0]:", err.getvalue())
        mock_render.assert_not_called()


class TestHandleReshapeSad(TempDirMixin, unittest.TestCase):
    def _make_args(self, input_path="-", x_field="ts", y_field="val", group_by=None):
        args = MagicMock()
        args.input_path = input_path
        args.x_field = x_field
        args.y_field = y_field
        args.group_by = group_by
        args.title = "Chart"
        args.fmt = "json"
        return args

    def _run(self, raw_text, **kwargs):
        from charts.cli import _handle_reshape

        mock_writer = MagicMock()
        with (
            patch("charts.cli._read_text", return_value=raw_text),
            capture_stderr() as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            _handle_reshape(self._make_args(**kwargs), writer=mock_writer)
        mock_writer.print_data.assert_not_called()
        return ctx.exception.code, err.getvalue()

    def test_handle_reshape_invalid_json_exits_1(self):
        code, err = self._run("not json {{")
        self.assertEqual(code, 1)
        self.assertIn("error: invalid JSON", err)

    def test_handle_reshape_non_array_json_exits_1(self):
        code, err = self._run('{"ts": 1}')
        self.assertEqual(code, 1)
        self.assertEqual(err, "error: input must be a JSON array of row objects\n")

    def test_handle_reshape_non_object_row_exits_1(self):
        code, err = self._run("[1, 2]")
        self.assertEqual(code, 1)
        self.assertEqual(err, "error: each row must be a JSON object\n")

    def test_handle_reshape_row_missing_x_field_exits_1(self):
        code, err = self._run('[{"val": 1}]')
        self.assertEqual(code, 1)
        self.assertEqual(err, "error: row missing --x field 'ts'\n")

    def test_handle_reshape_row_missing_y_field_exits_1(self):
        code, err = self._run('[{"ts": "2024-01-01"}]')
        self.assertEqual(code, 1)
        self.assertEqual(err, "error: row missing --y field 'val'\n")

    def test_handle_reshape_unreadable_input_raises_cli_error(self):
        from charts.cli import _handle_reshape
        from core.cli_errors import CLIError, ExitCode

        mock_writer = MagicMock()
        missing = str(Path(self.tmpdir) / "absent.json")
        with self.assertRaises(CLIError) as ctx:
            _handle_reshape(self._make_args(input_path=missing), writer=mock_writer)

        self.assertEqual(ctx.exception.code, ExitCode.ERROR)
        mock_writer.print_data.assert_not_called()


if __name__ == "__main__":
    unittest.main()
