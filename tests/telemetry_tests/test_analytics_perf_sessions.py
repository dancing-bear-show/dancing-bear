"""Tests for telemetry/otel/analytics/perf.py: p95 calculation and building
SessionPerf objects from accumulated per-session data."""

import unittest
from collections import defaultdict

from telemetry.otel.analytics.perf import (
    _build_session_perf_objects,
    _calc_p95,
    _new_perf_accumulator,
)
from telemetry.otel.cost_models import SessionPerf

# ---------------------------------------------------------------------------
# _calc_p95
# ---------------------------------------------------------------------------


class TestCalcP95(unittest.TestCase):
    def test_empty_list_returns_zero(self):
        self.assertEqual(_calc_p95([]), 0.0)

    def test_single_element_returns_that_element(self):
        self.assertEqual(_calc_p95([42.0]), 42.0)

    def test_small_list_under_20_returns_max(self):
        data = sorted([10.0, 50.0, 200.0, 500.0])
        self.assertEqual(_calc_p95(data), 500.0)

    def test_list_of_19_returns_last(self):
        data = sorted(float(i) for i in range(1, 20))  # 19 items
        self.assertEqual(_calc_p95(data), 19.0)

    def test_list_of_exactly_20_uses_index_formula(self):
        # 20 items, 0.95 index = int(20 * 0.95) = 19 → last element (clamped)
        data = sorted(float(i) for i in range(1, 21))  # [1.0 ... 20.0]
        idx = min(int(20 * 0.95), 19)  # = min(19, 19) = 19
        self.assertEqual(_calc_p95(data), data[idx])

    def test_list_of_100_uses_p95_index(self):
        data = sorted(float(i) for i in range(1, 101))  # [1.0 ... 100.0]
        idx = min(int(100 * 0.95), 99)  # = 95
        self.assertEqual(_calc_p95(data), data[idx])

    def test_large_list_clamped_to_last_index(self):
        """Verify the min(..., len-1) clamp guards edge cases."""
        data = [1.0] * 100
        # All same value, index is irrelevant — should return 1.0 not raise
        self.assertEqual(_calc_p95(data), 1.0)


# ---------------------------------------------------------------------------
# _build_session_perf_objects
# ---------------------------------------------------------------------------


class TestBuildSessionPerfObjects(unittest.TestCase):
    def _acc_with(self, **overrides) -> dict:
        acc = _new_perf_accumulator()
        for k, v in overrides.items():
            acc[k] = v
        return acc

    def test_returns_session_perf_instances(self):
        acc = self._acc_with(api_calls=2, error_count=0)
        result = _build_session_perf_objects({"s1": acc})
        self.assertIsInstance(result["s1"], SessionPerf)

    def test_error_rate_zero_guard_no_api_calls(self):
        acc = self._acc_with(api_calls=0, error_count=5)
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].error_rate, 0.0)

    def test_error_rate_computed_when_api_calls_nonzero(self):
        acc = self._acc_with(api_calls=4, error_count=1)
        result = _build_session_perf_objects({"s1": acc})
        self.assertAlmostEqual(result["s1"].error_rate, 0.25)

    def test_tool_failure_rate_zero_guard_no_tool_calls(self):
        acc = self._acc_with(tool_calls=0, tool_failures=3)
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].tool_failure_rate, 0.0)

    def test_tool_failure_rate_computed_when_tool_calls_nonzero(self):
        acc = self._acc_with(tool_calls=10, tool_failures=2)
        result = _build_session_perf_objects({"s1": acc})
        self.assertAlmostEqual(result["s1"].tool_failure_rate, 0.2)

    def test_avg_api_latency_computed(self):
        acc = self._acc_with(api_latencies=[100.0, 200.0, 300.0])
        result = _build_session_perf_objects({"s1": acc})
        self.assertAlmostEqual(result["s1"].avg_api_latency_ms, 200.0)

    def test_avg_api_latency_zero_when_no_latencies(self):
        acc = self._acc_with(api_latencies=[])
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].avg_api_latency_ms, 0.0)

    def test_p95_api_latency_computed(self):
        # 5 items → small list, returns max
        acc = self._acc_with(api_latencies=[10.0, 20.0, 30.0, 40.0, 500.0])
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].p95_api_latency_ms, 500.0)

    def test_total_api_wait_ms_is_sum_of_latencies(self):
        acc = self._acc_with(api_latencies=[100.0, 200.0, 700.0])
        result = _build_session_perf_objects({"s1": acc})
        self.assertAlmostEqual(result["s1"].total_api_wait_ms, 1000.0)

    def test_autonomy_ratio_zero_guard_no_prompt_count(self):
        acc = self._acc_with(api_calls=10, prompt_count=0)
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].autonomy_ratio, 0.0)

    def test_autonomy_ratio_computed_when_prompt_count_nonzero(self):
        acc = self._acc_with(api_calls=10, prompt_count=2)
        result = _build_session_perf_objects({"s1": acc})
        self.assertAlmostEqual(result["s1"].autonomy_ratio, 5.0)

    def test_model_mix_converted_to_plain_dict(self):
        mm = defaultdict(int)
        mm["claude-sonnet-4-6"] = 3
        acc = self._acc_with(model_mix=mm)
        result = _build_session_perf_objects({"s1": acc})
        self.assertIsInstance(result["s1"].model_mix, dict)
        self.assertEqual(result["s1"].model_mix, {"claude-sonnet-4-6": 3})

    def test_error_status_codes_converted_to_plain_dict(self):
        esc = defaultdict(int)
        esc["429"] = 2
        acc = self._acc_with(error_status_codes=esc)
        result = _build_session_perf_objects({"s1": acc})
        self.assertIsInstance(result["s1"].error_status_codes, dict)
        self.assertEqual(result["s1"].error_status_codes, {"429": 2})

    def test_tool_usage_converted_to_plain_dict(self):
        tu = defaultdict(int)
        tu["Bash"] = 5
        acc = self._acc_with(tool_usage=tu)
        result = _build_session_perf_objects({"s1": acc})
        self.assertIsInstance(result["s1"].tool_usage, dict)
        self.assertEqual(result["s1"].tool_usage, {"Bash": 5})

    def test_multiple_sessions_each_get_independent_objects(self):
        acc_a = self._acc_with(error_count=0, tool_calls=2)
        acc_b = self._acc_with(error_count=3, tool_calls=7)
        result = _build_session_perf_objects({"sess-a": acc_a, "sess-b": acc_b})
        self.assertIn("sess-a", result)
        self.assertIn("sess-b", result)
        self.assertEqual(result["sess-a"].error_count, 0)
        self.assertEqual(result["sess-b"].error_count, 3)
        self.assertEqual(result["sess-a"].tool_calls, 2)
        self.assertEqual(result["sess-b"].tool_calls, 7)

    def test_empty_input_returns_empty_dict(self):
        result = _build_session_perf_objects({})
        self.assertEqual(result, {})

    def test_latencies_are_sorted_before_p95(self):
        # Unsorted input should still produce correct p95 via sorted()
        # 5 items → max is 400.0
        acc = self._acc_with(api_latencies=[400.0, 10.0, 50.0, 200.0, 5.0])
        result = _build_session_perf_objects({"s1": acc})
        # max of sorted [5, 10, 50, 200, 400] = 400
        self.assertEqual(result["s1"].p95_api_latency_ms, 400.0)

    def test_session_perf_has_correct_error_count(self):
        acc = self._acc_with(error_count=7)
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].error_count, 7)

    def test_session_perf_has_correct_tool_calls(self):
        acc = self._acc_with(tool_calls=15)
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].tool_calls, 15)

    def test_session_perf_terminal_type_preserved(self):
        acc = self._acc_with(terminal_type="tmux")
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].terminal_type, "tmux")

    def test_session_perf_prompt_count_preserved(self):
        acc = self._acc_with(prompt_count=8)
        result = _build_session_perf_objects({"s1": acc})
        self.assertEqual(result["s1"].prompt_count, 8)


if __name__ == "__main__":
    unittest.main()
