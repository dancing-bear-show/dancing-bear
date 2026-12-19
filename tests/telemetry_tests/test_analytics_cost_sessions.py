"""Tests for session/model cost building and datapoint accumulation.

Tests for telemetry/otel/analytics/cost.py — cost analysis engine.
"""

import unittest
from collections import defaultdict
from datetime import datetime

from telemetry.otel.analytics.cost import (
    _accumulate_cost_datapoints,
    _build_model_costs,
    _build_session_costs,
    _build_session_timestamps,
)
from telemetry.otel.cost_models import SessionPerf
from telemetry.otel.models import (
    MetricDataPoint,
)
from tests.telemetry_tests.analytics_cost_helpers import (
    _make_api_request_dict,
    _nano,
    _utc,
)

# ---------------------------------------------------------------------------
# _build_session_timestamps
# ---------------------------------------------------------------------------


class TestBuildSessionTimestamps(unittest.TestCase):
    def test_empty_list(self):
        result = _build_session_timestamps([])
        self.assertEqual(result, {})

    def test_single_request(self):
        ts = _utc(2026, 7, 1, 10)
        req = _make_api_request_dict(session_id="s1", timestamp=ts)
        result = _build_session_timestamps([req])
        self.assertEqual(result["s1"]["first_seen"], ts)
        self.assertEqual(result["s1"]["last_seen"], ts)

    def test_first_seen_last_seen_tracked(self):
        t1 = _utc(2026, 7, 1, 10)
        t2 = _utc(2026, 7, 1, 11)
        t3 = _utc(2026, 7, 1, 12)
        reqs = [
            _make_api_request_dict(session_id="s1", timestamp=t2),
            _make_api_request_dict(session_id="s1", timestamp=t3),  # hits last_seen branch
            _make_api_request_dict(session_id="s1", timestamp=t1),  # hits first_seen branch
        ]
        result = _build_session_timestamps(reqs)
        self.assertEqual(result["s1"]["first_seen"], t1)
        self.assertEqual(result["s1"]["last_seen"], t3)

    def test_multiple_sessions_independent(self):
        t1 = _utc(2026, 7, 1)
        t2 = _utc(2026, 7, 2)
        reqs = [
            _make_api_request_dict(session_id="s1", timestamp=t1),
            _make_api_request_dict(session_id="s2", timestamp=t2),
        ]
        result = _build_session_timestamps(reqs)
        self.assertEqual(result["s1"]["first_seen"], t1)
        self.assertEqual(result["s2"]["first_seen"], t2)

    def test_later_timestamp_updates_last_seen(self):
        t1 = _utc(2026, 7, 1, 9)
        t2 = _utc(2026, 7, 1, 11)
        # t1 first, then t2 — should update last_seen to t2
        reqs = [
            _make_api_request_dict(session_id="s1", timestamp=t1),
            _make_api_request_dict(session_id="s1", timestamp=t2),
        ]
        result = _build_session_timestamps(reqs)
        self.assertEqual(result["s1"]["last_seen"], t2)

    def test_earlier_timestamp_updates_first_seen(self):
        t1 = _utc(2026, 7, 1, 9)
        t2 = _utc(2026, 7, 1, 7)
        # t1 first, then t2 which is earlier — should update first_seen to t2
        reqs = [
            _make_api_request_dict(session_id="s1", timestamp=t1),
            _make_api_request_dict(session_id="s1", timestamp=t2),
        ]
        result = _build_session_timestamps(reqs)
        self.assertEqual(result["s1"]["first_seen"], t2)


# ---------------------------------------------------------------------------
# _build_session_costs
# ---------------------------------------------------------------------------


class TestBuildSessionCosts(unittest.TestCase):
    def _make_session_model_data(
        self,
        session_id: str,
        model: str,
        input_tokens: int = 1_000_000,
        output_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
        api_calls: int = 1,
    ) -> dict:
        return {
            (session_id, model): {
                "api_calls": api_calls,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_creation_tokens": cache_creation_tokens,
                "cache_read_tokens": cache_read_tokens,
            }
        }

    def test_basic_cost_calculation(self):
        # sonnet-4-6: input=$3/M, output=$15/M
        data = self._make_session_model_data(
            "s1",
            "claude-sonnet-4-6",
            input_tokens=1_000_000,
            output_tokens=1_000_000,
        )
        costs = _build_session_costs(data)
        self.assertEqual(len(costs), 1)
        expected_cost = 3.0 + 15.0  # $3 input + $15 output
        self.assertAlmostEqual(costs[0].cost, expected_cost, places=6)
        self.assertEqual(costs[0].session_id, "s1")

    def test_cache_creation_costs(self):
        # sonnet-4-6 input=$3/M; cache_creation = input * 1.25 / 1M
        data = self._make_session_model_data(
            "s1",
            "claude-sonnet-4-6",
            input_tokens=0,
            output_tokens=0,
            cache_creation_tokens=1_000_000,
        )
        costs = _build_session_costs(data)
        expected = 3.0 * 1.25  # $3.75
        self.assertAlmostEqual(costs[0].cost, expected, places=6)

    def test_cache_read_costs(self):
        # sonnet-4-6 input=$3/M; cache_read = input * 0.1 / 1M
        data = self._make_session_model_data(
            "s1",
            "claude-sonnet-4-6",
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=1_000_000,
        )
        costs = _build_session_costs(data)
        expected = 3.0 * 0.1  # $0.30
        self.assertAlmostEqual(costs[0].cost, expected, places=6)

    def test_cache_read_costs_use_per_model_multiplier(self):
        # 1M cache-read tokens: input rate x that model's cache-read multiplier
        cases = [
            ("claude-opus-5-5", 4.0 * 0.05),  # $0.20
            ("claude-opus-5-5[1m]", 4.0 * 0.05),
            ("claude-fable-5-1", 10.0 * 0.025),  # $0.25
            ("claude-mythos-5-1", 10.0 * 0.025),
            ("claude-fable-5", 10.0 * 0.1),  # Fable 5 keeps the standard 0.1x
            ("claude-opus-5", 5.0 * 0.1),
        ]
        for model, expected in cases:
            with self.subTest(model=model):
                data = self._make_session_model_data(
                    "s1",
                    model,
                    input_tokens=0,
                    cache_read_tokens=1_000_000,
                )
                self.assertAlmostEqual(_build_session_costs(data)[0].cost, expected, places=6)

    def test_efficiency_ratio(self):
        data = self._make_session_model_data(
            "s1",
            "claude-haiku-4-5",
            input_tokens=200,
            output_tokens=50,
        )
        costs = _build_session_costs(data)
        self.assertAlmostEqual(costs[0].efficiency_ratio, 50 / 200, places=6)

    def test_efficiency_ratio_zero_input_tokens(self):
        # Guard against ZeroDivisionError when input_tokens==0
        data = self._make_session_model_data(
            "s1",
            "claude-haiku-4-5",
            input_tokens=0,
            output_tokens=100,
        )
        costs = _build_session_costs(data)
        self.assertEqual(costs[0].efficiency_ratio, 0.0)

    def test_timestamps_attached(self):
        data = self._make_session_model_data("s1", "claude-haiku-4-5")
        ts_first = _utc(2026, 7, 1, 9)
        ts_last = _utc(2026, 7, 1, 11)
        session_timestamps = {"s1": {"first_seen": ts_first, "last_seen": ts_last}}
        costs = _build_session_costs(data, session_timestamps=session_timestamps)
        self.assertEqual(costs[0].first_seen, ts_first)
        self.assertEqual(costs[0].last_seen, ts_last)

    def test_timestamps_none_when_not_provided(self):
        data = self._make_session_model_data("s1", "claude-haiku-4-5")
        costs = _build_session_costs(data)
        self.assertIsNone(costs[0].first_seen)
        self.assertIsNone(costs[0].last_seen)

    def test_perf_attached(self):
        data = self._make_session_model_data("s1", "claude-haiku-4-5")
        perf = SessionPerf(error_count=2, error_rate=0.1)
        costs = _build_session_costs(data, session_perf={"s1": perf})
        self.assertEqual(costs[0].perf, perf)

    def test_perf_none_when_not_provided(self):
        data = self._make_session_model_data("s1", "claude-haiku-4-5")
        costs = _build_session_costs(data)
        self.assertIsNone(costs[0].perf)

    def test_sorted_by_session_id(self):
        data = {
            ("s-bravo", "claude-haiku-4-5"): {
                "api_calls": 1,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
            },
            ("s-alpha", "claude-haiku-4-5"): {
                "api_calls": 1,
                "input_tokens": 20,
                "output_tokens": 10,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
            },
        }
        costs = _build_session_costs(data)
        self.assertEqual(costs[0].session_id, "s-alpha")
        self.assertEqual(costs[1].session_id, "s-bravo")

    def test_multiple_models_same_session_summed(self):
        data = {
            ("s1", "claude-haiku-4-5"): {
                "api_calls": 1,
                "input_tokens": 100_000,
                "output_tokens": 50_000,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
            },
            ("s1", "claude-sonnet-4-6"): {
                "api_calls": 2,
                "input_tokens": 200_000,
                "output_tokens": 100_000,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
            },
        }
        costs = _build_session_costs(data)
        self.assertEqual(len(costs), 1)
        self.assertEqual(costs[0].api_calls, 3)
        self.assertEqual(costs[0].input_tokens, 300_000)
        self.assertEqual(costs[0].output_tokens, 150_000)
        # Cost: haiku input 0.1¢ + haiku output 0.25¢ + sonnet input 0.6¢ + sonnet output 1.5¢
        haiku_cost = (100_000 * 1.0 / 1_000_000) + (50_000 * 5.0 / 1_000_000)
        sonnet_cost = (200_000 * 3.0 / 1_000_000) + (100_000 * 15.0 / 1_000_000)
        self.assertAlmostEqual(costs[0].cost, haiku_cost + sonnet_cost, places=6)
        # input 300_000, output 150_000 -> efficiency_ratio = 150_000 / 300_000 = 0.5
        self.assertAlmostEqual(costs[0].efficiency_ratio, 0.5, places=6)


# ---------------------------------------------------------------------------
# _build_model_costs
# ---------------------------------------------------------------------------


class TestBuildModelCosts(unittest.TestCase):
    def _make_model_data(
        self,
        model_name: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
        api_calls: int = 1,
    ) -> dict:
        return {
            model_name: {
                "api_calls": api_calls,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_creation_tokens": cache_creation_tokens,
                "cache_read_tokens": cache_read_tokens,
            }
        }

    def test_basic_cost_calculation(self):
        # haiku: $1/M input, $5/M output
        data = self._make_model_data(
            "claude-haiku-4-5",
            input_tokens=1_000_000,
            output_tokens=1_000_000,
        )
        costs = _build_model_costs(data)
        self.assertEqual(len(costs), 1)
        self.assertAlmostEqual(costs[0].cost, 6.0, places=6)  # $1 + $5

    def test_cache_creation_multiplier(self):
        # haiku: $1/M input; cache_creation = 1 * 1.25 = $1.25
        data = self._make_model_data("claude-haiku-4-5", cache_creation_tokens=1_000_000)
        costs = _build_model_costs(data)
        self.assertAlmostEqual(costs[0].cost, 1.25, places=6)

    def test_cache_read_multiplier(self):
        # haiku: $1/M input; cache_read = 1 * 0.1 = $0.10
        data = self._make_model_data("claude-haiku-4-5", cache_read_tokens=1_000_000)
        costs = _build_model_costs(data)
        self.assertAlmostEqual(costs[0].cost, 0.10, places=6)

    def test_efficiency_ratio(self):
        data = self._make_model_data("claude-haiku-4-5", input_tokens=400, output_tokens=100)
        costs = _build_model_costs(data)
        self.assertAlmostEqual(costs[0].efficiency_ratio, 100 / 400, places=6)

    def test_efficiency_ratio_zero_input(self):
        data = self._make_model_data("claude-haiku-4-5", input_tokens=0, output_tokens=100)
        costs = _build_model_costs(data)
        self.assertEqual(costs[0].efficiency_ratio, 0.0)

    def test_sorted_by_model_name(self):
        data = {
            "claude-sonnet-4-6": {
                "api_calls": 1,
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
            },
            "claude-haiku-4-5": {
                "api_calls": 1,
                "input_tokens": 200,
                "output_tokens": 80,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
            },
        }
        costs = _build_model_costs(data)
        self.assertEqual(costs[0].model_name, "claude-haiku-4-5")
        self.assertEqual(costs[1].model_name, "claude-sonnet-4-6")


# ---------------------------------------------------------------------------
# _accumulate_cost_datapoints
# ---------------------------------------------------------------------------


class TestAccumulateCostDatapoints(unittest.TestCase):
    def _make_metric_point(self, value: float, dt: datetime) -> MetricDataPoint:
        ts_nano = _nano(dt)
        return MetricDataPoint(
            start_time_unix_nano=ts_nano,
            time_unix_nano=ts_nano,
            value=value,
        )

    def test_no_since_dt_accumulates_all(self):
        daily_cost: dict[str, float] = defaultdict(float)
        daily_calls: dict[str, int] = defaultdict(int)
        points = [
            self._make_metric_point(1.5, _utc(2026, 7, 1)),
            self._make_metric_point(2.0, _utc(2026, 7, 2)),
        ]
        _accumulate_cost_datapoints(points, None, daily_cost, daily_calls)
        self.assertAlmostEqual(daily_cost["2026-07-01"], 1.5, places=6)
        self.assertAlmostEqual(daily_cost["2026-07-02"], 2.0, places=6)
        self.assertEqual(daily_calls["2026-07-01"], 1)

    def test_since_dt_filters_earlier_points(self):
        daily_cost: dict[str, float] = defaultdict(float)
        daily_calls: dict[str, int] = defaultdict(int)
        since = _utc(2026, 7, 2)
        points = [
            self._make_metric_point(1.5, _utc(2026, 7, 1)),  # strictly before cutoff — excluded
            self._make_metric_point(
                2.0, _utc(2026, 7, 2)
            ),  # equal to cutoff — included (filter is <, not <=)
            self._make_metric_point(3.0, _utc(2026, 7, 3)),  # after cutoff — included
        ]
        _accumulate_cost_datapoints(points, since, daily_cost, daily_calls)
        self.assertNotIn("2026-07-01", daily_cost)
        self.assertAlmostEqual(daily_cost["2026-07-02"], 2.0, places=6)
        self.assertAlmostEqual(daily_cost["2026-07-03"], 3.0, places=6)
        self.assertEqual(daily_calls["2026-07-03"], 1)

    def test_accumulates_multiple_points_same_date(self):
        daily_cost: dict[str, float] = defaultdict(float)
        daily_calls: dict[str, int] = defaultdict(int)
        # Two points on same date
        t1 = _utc(2026, 7, 1, 9)
        t2 = _utc(2026, 7, 1, 14)
        points = [
            self._make_metric_point(1.0, t1),
            self._make_metric_point(2.0, t2),
        ]
        _accumulate_cost_datapoints(points, None, daily_cost, daily_calls)
        self.assertAlmostEqual(daily_cost["2026-07-01"], 3.0, places=6)
        self.assertEqual(daily_calls["2026-07-01"], 2)

    def test_empty_points(self):
        daily_cost: dict[str, float] = defaultdict(float)
        daily_calls: dict[str, int] = defaultdict(int)
        _accumulate_cost_datapoints([], None, daily_cost, daily_calls)
        self.assertFalse(daily_cost)
        self.assertFalse(daily_calls)


if __name__ == "__main__":
    unittest.main()
