"""Tests for telemetry/otel/models.py OTLP dataclasses: MetricDataPoint,
OTLPMetric and OTLPMetricsRecord."""

import unittest
from datetime import UTC, datetime

from telemetry.otel.models import (
    MetricDataPoint,
    OTLPMetric,
    OTLPMetricsRecord,
)
from tests.telemetry_tests.otel_models_helpers import _attr_dict, _resource_dict


def _datapoint_dict(
    value: float = 42.0,
    time_ns: int = 1_700_000_000_000_000_000,
    start_ns: int = 1_699_000_000_000_000_000,
    attrs=None,
) -> dict:
    d: dict = {
        "asDouble": value,
        "timeUnixNano": time_ns,
        "startTimeUnixNano": start_ns,
    }
    if attrs:
        d["attributes"] = attrs
    return d


def _sum_metric_dict(name: str = "my.metric", data_points=None) -> dict:
    dps = data_points if data_points is not None else [_datapoint_dict()]
    return {
        "name": name,
        "description": "A test metric",
        "unit": "By",
        "sum": {
            "dataPoints": dps,
            "aggregationTemporality": 2,
            "isMonotonic": True,
        },
    }


def _gauge_metric_dict(name: str = "my.gauge") -> dict:
    return {
        "name": name,
        "description": "A gauge metric",
        "unit": "1",
        "gauge": {
            "dataPoints": [_datapoint_dict(value=7.0)],
        },
    }


# ---------------------------------------------------------------------------
# MetricDataPoint
# ---------------------------------------------------------------------------

# Use a fixed nanosecond timestamp that maps to a known UTC time.
# 1700000000 seconds = 2023-11-14T22:13:20Z
_TIME_NS = 1_700_000_000_000_000_000
_START_NS = 1_699_900_000_000_000_000


class TestMetricDataPointFromDict(unittest.TestCase):
    def test_basic_parse(self):
        dp = MetricDataPoint.from_dict(
            _datapoint_dict(value=5.5, time_ns=_TIME_NS, start_ns=_START_NS)
        )
        self.assertAlmostEqual(dp.value, 5.5)
        self.assertEqual(dp.time_unix_nano, _TIME_NS)
        self.assertEqual(dp.start_time_unix_nano, _START_NS)

    def test_attributes_parsed(self):
        dp = MetricDataPoint.from_dict(
            _datapoint_dict(attrs=[_attr_dict("env", stringValue="prod")])
        )
        self.assertEqual(len(dp.attributes), 1)
        self.assertEqual(dp.attributes[0].key, "env")

    def test_defaults_when_fields_missing(self):
        dp = MetricDataPoint.from_dict({})
        self.assertAlmostEqual(dp.value, 0.0)
        self.assertEqual(dp.time_unix_nano, 0)
        self.assertEqual(dp.start_time_unix_nano, 0)

    def test_integer_point_reads_as_int(self):
        # OTLP JSON encodes an integer point as a string "asInt" with no asDouble.
        dp = MetricDataPoint.from_dict({"timeUnixNano": str(_TIME_NS), "asInt": "1234"})
        self.assertAlmostEqual(dp.value, 1234.0)

    def test_as_double_wins_over_as_int(self):
        dp = MetricDataPoint.from_dict({"asDouble": 1.5, "asInt": "9"})
        self.assertAlmostEqual(dp.value, 1.5)

    def test_unusable_time_raises_value_error(self):
        for bad in (None, "garbage", -1, 2**70):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                MetricDataPoint.from_dict({"timeUnixNano": bad})

    def test_unusable_start_time_defaults_to_zero(self):
        dp = MetricDataPoint.from_dict({"timeUnixNano": _TIME_NS, "startTimeUnixNano": "x"})
        self.assertEqual(dp.start_time_unix_nano, 0)

    def test_non_string_attribute_key_becomes_empty(self):
        dp = MetricDataPoint.from_dict(
            {"attributes": [{"key": [], "value": {"stringValue": "v"}}, None, "x"]}
        )
        self.assertEqual([a.key for a in dp.attributes], [""])


class TestMetricDataPointTimestampProperties(unittest.TestCase):
    def setUp(self):
        self.dp = MetricDataPoint.from_dict(_datapoint_dict(time_ns=_TIME_NS, start_ns=_START_NS))

    def test_timestamp_is_datetime(self):
        self.assertIsInstance(self.dp.timestamp, datetime)
        # Ground-truth literal: nano_to_datetime(1_700_000_000_000_000_000) -> 2023-11-14T22:13:20Z
        self.assertEqual(self.dp.timestamp, datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC))

    def test_timestamp_is_utc(self):
        self.assertEqual(self.dp.timestamp.tzinfo, UTC)

    def test_start_timestamp_is_datetime(self):
        self.assertIsInstance(self.dp.start_timestamp, datetime)
        # Ground-truth literal: nano_to_datetime(1_699_900_000_000_000_000) -> 2023-11-13T18:26:40Z
        self.assertEqual(self.dp.start_timestamp, datetime(2023, 11, 13, 18, 26, 40, tzinfo=UTC))

    def test_start_timestamp_is_utc(self):
        self.assertEqual(self.dp.start_timestamp.tzinfo, UTC)

    def test_timestamp_before_start_timestamp(self):
        # _TIME_NS > _START_NS so timestamp should be later
        self.assertGreater(self.dp.timestamp, self.dp.start_timestamp)


class TestMetricDataPointGetAttr(unittest.TestCase):
    def setUp(self):
        self.dp = MetricDataPoint.from_dict(
            _datapoint_dict(
                attrs=[
                    _attr_dict("region", stringValue="us-east-1"),
                    _attr_dict("cost", doubleValue=1.5),
                ]
            )
        )

    def test_get_attr_found(self):
        self.assertEqual(self.dp.get_attr("region"), "us-east-1")

    def test_get_attr_not_found(self):
        self.assertIsNone(self.dp.get_attr("missing"))

    def test_get_attr_as_float_found(self):
        self.assertAlmostEqual(self.dp.get_attr_as_float("cost"), 1.5)

    def test_get_attr_as_float_not_found(self):
        self.assertIsNone(self.dp.get_attr_as_float("missing"))


# ---------------------------------------------------------------------------
# OTLPMetric
# ---------------------------------------------------------------------------


class TestOTLPMetricFromDict(unittest.TestCase):
    def test_sum_with_data_points(self):
        """Happy path: sum present with populated dataPoints."""
        m = OTLPMetric.from_dict(_sum_metric_dict())
        self.assertEqual(m.name, "my.metric")
        self.assertEqual(m.unit, "By")
        self.assertEqual(len(m.data_points), 1)
        self.assertAlmostEqual(m.data_points[0].value, 42.0)
        self.assertEqual(m.aggregation_temporality, 2)
        self.assertTrue(m.is_monotonic)

    def test_sum_present_but_empty_data_points_uses_sum_not_gauge(self):
        """Critical edge case: sum key present with empty dataPoints must NOT fall back to gauge.

        Using ``or`` instead of ``is not None`` would wrongly pick up gauge here.
        """
        d = {
            "name": "empty.sum",
            "description": "",
            "unit": "1",
            "sum": {
                "dataPoints": [],  # empty — but sum IS present
                "aggregationTemporality": 2,
                "isMonotonic": True,
            },
            "gauge": {
                "dataPoints": [_datapoint_dict(value=999.0)],  # must be ignored
            },
        }
        m = OTLPMetric.from_dict(d)
        # data_points must be empty because we respected sum, not gauge
        self.assertEqual(len(m.data_points), 0)
        # aggregation_temporality came from sum, not the default 1
        self.assertEqual(m.aggregation_temporality, 2)

    def test_sum_absent_falls_back_to_gauge(self):
        """When there is no sum key at all, use gauge.dataPoints."""
        m = OTLPMetric.from_dict(_gauge_metric_dict())
        self.assertEqual(m.name, "my.gauge")
        self.assertEqual(len(m.data_points), 1)
        self.assertAlmostEqual(m.data_points[0].value, 7.0)
        # No sum: aggregation_temporality and is_monotonic keep defaults
        self.assertEqual(m.aggregation_temporality, 1)
        self.assertTrue(m.is_monotonic)

    def test_defaults_when_minimal_dict(self):
        m = OTLPMetric.from_dict({"name": "x"})
        self.assertEqual(m.name, "x")
        self.assertEqual(m.description, "")
        self.assertEqual(m.unit, "")
        self.assertEqual(m.data_points, [])


# ---------------------------------------------------------------------------
# OTLPMetricsRecord
# ---------------------------------------------------------------------------


def _otlp_metrics_wrapper(service_name: str = "svc", metrics=None) -> dict:
    """Build a full OTLP resourceMetrics wrapper dict."""
    if metrics is None:
        metrics = [_sum_metric_dict()]
    return {
        "resourceMetrics": [
            {
                "resource": _resource_dict(_attr_dict("service.name", stringValue=service_name)),
                "scopeMetrics": [
                    {
                        "scope": {"name": "my.scope", "version": "0.1"},
                        "metrics": metrics,
                    }
                ],
            }
        ]
    }


def _simplified_metrics_dict(service_name: str = "svc", metrics=None) -> dict:
    """Build a simplified (non-wrapper) metrics record dict."""
    metrics = metrics or [_sum_metric_dict()]
    return {
        "resource": _resource_dict(_attr_dict("service.name", stringValue=service_name)),
        "scopeMetrics": [
            {
                "scope": {"name": "simple.scope", "version": "0.2"},
                "metrics": metrics,
            }
        ],
    }


class TestOTLPMetricsRecordFromDict(unittest.TestCase):
    def test_otlp_wrapper_format(self):
        rec = OTLPMetricsRecord.from_dict(_otlp_metrics_wrapper())
        self.assertEqual(rec.resource.service_name, "svc")
        self.assertEqual(rec.scope_name, "my.scope")
        self.assertEqual(rec.scope_version, "0.1")
        self.assertEqual(len(rec.metrics), 1)

    def test_otlp_wrapper_empty_resource_metrics_list(self):
        """Empty resourceMetrics list: OTLP shape detected, empty record produced — no IndexError."""
        rec = OTLPMetricsRecord.from_dict({"resourceMetrics": []})
        self.assertEqual(rec.metrics, [])
        self.assertEqual(rec.scope_name, "")

    def test_simplified_format(self):
        rec = OTLPMetricsRecord.from_dict(_simplified_metrics_dict())
        self.assertEqual(rec.resource.service_name, "svc")
        self.assertEqual(rec.scope_name, "simple.scope")
        self.assertEqual(rec.scope_version, "0.2")
        self.assertEqual(len(rec.metrics), 1)

    def test_empty_dict_gives_empty_record(self):
        rec = OTLPMetricsRecord.from_dict({})
        self.assertEqual(rec.metrics, [])
        self.assertEqual(rec.scope_name, "")

    def test_empty_scope_metrics_list_is_guarded(self):
        """resourceMetrics present but scopeMetrics=[] must not IndexError; yields empty record."""
        rec = OTLPMetricsRecord.from_dict(
            {"resourceMetrics": [{"resource": {}, "scopeMetrics": []}]}
        )
        self.assertEqual(rec.metrics, [])
        self.assertEqual(rec.scope_name, "")


class TestOTLPMetricsRecordMetricsByName(unittest.TestCase):
    def setUp(self):
        metrics = [
            _sum_metric_dict(name="app.cpu.usage"),
            _sum_metric_dict(name="app.mem.usage"),
            _sum_metric_dict(name="http.requests"),
        ]
        self.rec = OTLPMetricsRecord.from_dict(_otlp_metrics_wrapper(metrics=metrics))

    def test_exact_name_match(self):
        found = self.rec.metrics_by_name("http.requests")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, "http.requests")
        self.assertNotIn("app.cpu.usage", [m.name for m in found])

    def test_glob_prefix(self):
        found = self.rec.metrics_by_name("app.*")
        self.assertEqual(len(found), 2)
        self.assertEqual(sorted(m.name for m in found), ["app.cpu.usage", "app.mem.usage"])

    def test_no_match_returns_empty_list(self):
        found = self.rec.metrics_by_name("nonexistent.*")
        self.assertEqual(found, [])


class TestOTLPMetricsRecordEarliestTimestamp(unittest.TestCase):
    def test_returns_earliest(self):
        earlier_ns = 1_699_000_000_000_000_000
        later_ns = 1_700_000_000_000_000_000
        metrics = [
            _sum_metric_dict(name="a", data_points=[_datapoint_dict(time_ns=later_ns)]),
            _sum_metric_dict(name="b", data_points=[_datapoint_dict(time_ns=earlier_ns)]),
        ]
        rec = OTLPMetricsRecord.from_dict(_otlp_metrics_wrapper(metrics=metrics))
        ts = rec.earliest_timestamp()
        self.assertIsNotNone(ts)
        self.assertIsInstance(ts, datetime)
        # Ground-truth literal: nano_to_datetime(1_699_000_000_000_000_000) -> 2023-11-03T08:26:40Z
        self.assertEqual(ts, datetime(2023, 11, 3, 8, 26, 40, tzinfo=UTC))

    def test_no_data_points_returns_none(self):
        metrics = [_sum_metric_dict(name="empty", data_points=[])]
        rec = OTLPMetricsRecord.from_dict(_otlp_metrics_wrapper(metrics=metrics))
        self.assertIsNone(rec.earliest_timestamp())

    def test_no_metrics_returns_none(self):
        rec = OTLPMetricsRecord.from_dict(_otlp_metrics_wrapper(metrics=[]))
        self.assertIsNone(rec.earliest_timestamp())


if __name__ == "__main__":
    unittest.main()
