"""Tests for charts/reshape.py: json_to_spec and _coerce_series.

Covers:
  - reshape.json_to_spec: happy path + sad paths
  - reshape._coerce_series: happy path + sad paths
"""

from __future__ import annotations

import unittest

# ---------------------------------------------------------------------------
# Minimal valid chart spec dict for reshape tests
# ---------------------------------------------------------------------------


def _raw_spec(kind: str = "line") -> dict:
    return {
        "title": "My Chart",
        "x_field": "ts",
        "kind": kind,
        "series": [
            {
                "name": "alpha",
                "data": [{"ts": "2024-01-01", "value": 1.0}],
            }
        ],
    }


# ---------------------------------------------------------------------------
# reshape.json_to_spec — happy paths
# ---------------------------------------------------------------------------


class TestJsonToSpecHappy(unittest.TestCase):
    def test_line_spec_parsed(self):
        from charts.reshape import json_to_spec
        from charts.types.line import LineChartSpec

        spec = json_to_spec(_raw_spec("line"))
        self.assertIsInstance(spec, LineChartSpec)
        self.assertEqual(spec.title, "My Chart")
        self.assertEqual(spec.x_field, "ts")
        self.assertEqual(len(spec.series), 1)

    def test_bar_spec_parsed(self):
        from charts.reshape import json_to_spec
        from charts.types.bar import BarChartSpec

        raw = _raw_spec("bar")
        spec = json_to_spec(raw)
        self.assertIsInstance(spec, BarChartSpec)

    def test_area_spec_parsed(self):
        from charts.reshape import json_to_spec
        from charts.types.area import AreaChartSpec

        spec = json_to_spec(_raw_spec("area"))
        self.assertIsInstance(spec, AreaChartSpec)

    def test_dual_spec_parsed(self):
        from charts.reshape import json_to_spec
        from charts.types.dual import DualAxisChartSpec

        spec = json_to_spec(_raw_spec("dual"))
        self.assertIsInstance(spec, DualAxisChartSpec)

    def test_defaults_to_line_when_kind_absent(self):
        from charts.reshape import json_to_spec
        from charts.types.line import LineChartSpec

        raw = {k: v for k, v in _raw_spec().items() if k != "kind"}
        spec = json_to_spec(raw)
        self.assertIsInstance(spec, LineChartSpec)

    def test_series_color_and_label_preserved(self):
        from charts.reshape import json_to_spec

        raw = {
            "title": "T",
            "x_field": "ts",
            "series": [
                {
                    "name": "s",
                    "data": [{"ts": "2024-01-01", "value": 3.0}],
                    "color": "#ff0000",
                    "label": "My Label",
                }
            ],
        }
        spec = json_to_spec(raw)
        self.assertEqual(spec.series[0].color, "#ff0000")
        self.assertEqual(spec.series[0].label, "My Label")

    def test_optional_fields_forwarded(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec()
        raw["width_px"] = 800
        raw["height_px"] = 600
        raw["dpi"] = 72
        spec = json_to_spec(raw)
        self.assertEqual(spec.width_px, 800)
        self.assertEqual(spec.height_px, 600)
        self.assertEqual(spec.dpi, 72)


# ---------------------------------------------------------------------------
# reshape.json_to_spec — sad paths
# ---------------------------------------------------------------------------


class TestJsonToSpecSad(unittest.TestCase):
    def test_non_dict_raises(self):
        from charts.reshape import json_to_spec

        with self.assertRaises(ValueError) as ctx:
            json_to_spec([1, 2, 3])
        self.assertIn("JSON object", str(ctx.exception))

    def test_missing_title_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec()
        del raw["title"]
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("title", str(ctx.exception))

    def test_missing_x_field_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec()
        del raw["x_field"]
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("x_field", str(ctx.exception))

    def test_missing_series_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec()
        del raw["series"]
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("series", str(ctx.exception))

    def test_empty_series_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec()
        raw["series"] = []
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("series", str(ctx.exception))

    def test_unknown_kind_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec()
        raw["kind"] = "scatter"
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("scatter", str(ctx.exception))

    def test_bar_invalid_orientation_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec("bar")
        raw["orientation"] = "diagonal"
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("orientation", str(ctx.exception))

    def test_bar_invalid_bar_width_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec("bar")
        raw["bar_width"] = -1
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("bar_width", str(ctx.exception))

    def test_area_invalid_alpha_raises(self):
        from charts.reshape import json_to_spec

        raw = _raw_spec("area")
        raw["alpha"] = 2.0
        with self.assertRaises(ValueError) as ctx:
            json_to_spec(raw)
        self.assertIn("alpha", str(ctx.exception))


# ---------------------------------------------------------------------------
# reshape._coerce_series — happy path + sad paths
# ---------------------------------------------------------------------------


class TestCoerceSeries(unittest.TestCase):
    def test_happy_path_returns_series_specs(self):
        from charts.reshape import _coerce_series
        from charts.types.base import SeriesSpec

        raw = [
            {"name": "s1", "data": [{"ts": "2024-01-01", "value": 1.0}]},
            {"name": "s2", "data": [{"ts": "2024-01-02", "value": 2.0}]},
        ]
        result = _coerce_series(raw, "ts")
        self.assertEqual(len(result), 2)
        self.assertIsInstance(result[0], SeriesSpec)
        self.assertEqual(result[0].name, "s1")
        self.assertEqual(result[1].name, "s2")

    def test_y_axis_defaults_to_left(self):
        from charts.reshape import _coerce_series

        raw = [{"name": "s", "data": [{"ts": "A", "value": 1.0}]}]
        result = _coerce_series(raw, "ts")
        self.assertEqual(result[0].y_axis, "left")

    def test_y_axis_overridden(self):
        from charts.reshape import _coerce_series

        raw = [{"name": "s", "y_axis": "right", "data": [{"ts": "A", "value": 1.0}]}]
        result = _coerce_series(raw, "ts")
        self.assertEqual(result[0].y_axis, "right")

    def test_non_dict_series_element_raises(self):
        from charts.reshape import _coerce_series

        with self.assertRaises(ValueError) as ctx:
            _coerce_series(["not_a_dict"], "ts")
        self.assertIn("series[0]", str(ctx.exception))

    def test_missing_name_raises(self):
        from charts.reshape import _coerce_series

        raw = [{"data": [{"ts": "A", "value": 1.0}]}]
        with self.assertRaises(ValueError) as ctx:
            _coerce_series(raw, "ts")
        self.assertIn("name", str(ctx.exception))

    def test_data_not_list_raises(self):
        from charts.reshape import _coerce_series

        raw = [{"name": "s", "data": "not_a_list"}]
        with self.assertRaises(ValueError) as ctx:
            _coerce_series(raw, "ts")
        self.assertIn("data", str(ctx.exception))

    def test_row_missing_x_field_raises(self):
        from charts.reshape import _coerce_series

        raw = [{"name": "s", "data": [{"WRONG": "A", "value": 1.0}]}]
        with self.assertRaises(ValueError) as ctx:
            _coerce_series(raw, "ts")
        self.assertIn("ts", str(ctx.exception))

    def test_row_missing_value_raises(self):
        from charts.reshape import _coerce_series

        raw = [{"name": "s", "data": [{"ts": "A"}]}]
        with self.assertRaises(ValueError) as ctx:
            _coerce_series(raw, "ts")
        self.assertIn("value", str(ctx.exception))

    def test_non_numeric_value_raises(self):
        from charts.reshape import _coerce_series

        raw = [{"name": "s", "data": [{"ts": "A", "value": "not_a_number"}]}]
        with self.assertRaises(ValueError) as ctx:
            _coerce_series(raw, "ts")
        self.assertIn("numeric", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
