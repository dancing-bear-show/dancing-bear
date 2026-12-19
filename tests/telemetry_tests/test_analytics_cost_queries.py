"""Tests for the get_all_costs, get_daily_costs and get_model_performance queries.

Tests for telemetry/otel/analytics/cost.py — cost analysis engine.
"""

import unittest
from unittest import mock

from telemetry.otel.analytics.cost import (
    get_all_costs,
    get_daily_costs,
    get_model_performance,
)
from telemetry.otel.models import (
    OTLPEvent,
    OTLPEventsRecord,
)
from tests.telemetry_tests.analytics_cost_helpers import (
    _attr,
    _make_api_request_event,
    _make_error_event,
    _make_events_record,
    _make_prompt_event,
    _make_tool_event,
    _nano,
    _utc,
)

# ---------------------------------------------------------------------------
# get_all_costs — integration with mocked OTLPReader
# ---------------------------------------------------------------------------


class TestGetAllCosts(unittest.TestCase):
    def _make_simple_record(
        self,
        session_id: str = "sess-1",
        model: str = "claude-sonnet-4-6",
        input_tokens: int = 1000,
        output_tokens: int = 500,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> OTLPEventsRecord:
        event = _make_api_request_event(
            session_id=session_id,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cache_read_tokens=cache_read_tokens,
        )
        return _make_events_record([event])

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_basic_get_all_costs(self, mock_reader_cls):
        record = self._make_simple_record(
            session_id="sess-1",
            model="claude-sonnet-4-6",
            input_tokens=1_000_000,
            output_tokens=1_000_000,
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        data_dir = OTLPDataDir.default()

        result = get_all_costs(data_dir=data_dir)

        self.assertEqual(result.total_api_calls, 1)
        self.assertEqual(result.total_input_tokens, 1_000_000)
        self.assertEqual(result.total_output_tokens, 1_000_000)
        expected_cost = 3.0 + 15.0  # sonnet: $3 in + $15 out
        self.assertAlmostEqual(result.total_cost, expected_cost, places=4)
        self.assertEqual(len(result.by_session), 1)
        self.assertEqual(len(result.by_model), 1)
        self.assertEqual(result.by_session[0].session_id, "sess-1")
        self.assertEqual(result.by_model[0].model_name, "claude-sonnet-4-6")

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_efficiency_ratio_calculation(self, mock_reader_cls):
        record = self._make_simple_record(
            input_tokens=400_000,
            output_tokens=100_000,
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_all_costs(data_dir=OTLPDataDir.default())
        self.assertAlmostEqual(result.efficiency_ratio, 100_000 / 400_000, places=6)

    @mock.patch("telemetry.otel.analytics.cost.OTLPDataDir")
    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_no_data_dir_uses_from_env(self, mock_reader_cls, mock_data_dir_cls):
        mock_data_dir_cls.from_env.return_value = mock.MagicMock()
        mock_reader_cls.return_value.read_events.return_value = []
        result = get_all_costs()
        mock_data_dir_cls.from_env.assert_called_once()
        self.assertEqual(result.total_api_calls, 0)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_explicit_data_dir_skips_from_env(self, mock_reader_cls):
        from telemetry.otel.reader import OTLPDataDir

        data_dir = OTLPDataDir.default()
        mock_reader_cls.return_value.read_events.return_value = []
        get_all_costs(data_dir=data_dir)
        # OTLPReader should be called with the provided data_dir
        mock_reader_cls.assert_called_once_with(data_dir)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_cache_savings_estimated(self, mock_reader_cls):
        # Cache reads reduce effective input cost
        # Fixture: input=800_000, cache_read=200_000, output=500, model=claude-sonnet-4-6
        # total_cost = (800_000*3.0 + 500*15.0 + 200_000*3.0*0.1) / 1_000_000 = 2.4675
        # input_ratio = 800_000 / (800_000 + 200_000) = 0.8
        # cache_savings = 2.4675 * (1 - 0.8) * 0.9 = 0.44415
        record = self._make_simple_record(
            input_tokens=800_000,
            cache_read_tokens=200_000,
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_all_costs(data_dir=OTLPDataDir.default())
        self.assertAlmostEqual(result.total_cache_savings, 0.44415, places=4)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_since_cutoff_filters_events(self, mock_reader_cls):
        # Event before cutoff is excluded; event after is included
        old_event = _make_api_request_event(
            session_id="sess-old",
            model="claude-haiku-4-5",
            input_tokens=500,
            dt=_utc(2026, 1, 1),
        )
        new_event = _make_api_request_event(
            session_id="sess-new",
            model="claude-haiku-4-5",
            input_tokens=1000,
            dt=_utc(2026, 7, 15),
        )
        record = _make_events_record([old_event, new_event])
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        since = _utc(2026, 7, 1)
        result = get_all_costs(data_dir=OTLPDataDir.default(), since=since)
        self.assertEqual(result.total_api_calls, 1)
        self.assertEqual(result.total_input_tokens, 1000)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_multiple_sessions(self, mock_reader_cls):
        r1 = self._make_simple_record(session_id="s1", input_tokens=100)
        r2 = self._make_simple_record(session_id="s2", input_tokens=200)
        mock_reader_cls.return_value.read_events.return_value = [r1, r2]
        from telemetry.otel.reader import OTLPDataDir

        result = get_all_costs(data_dir=OTLPDataDir.default())
        self.assertEqual(result.total_api_calls, 2)
        self.assertEqual(len(result.by_session), 2)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_empty_events_zero_cost(self, mock_reader_cls):
        mock_reader_cls.return_value.read_events.return_value = []
        from telemetry.otel.reader import OTLPDataDir

        result = get_all_costs(data_dir=OTLPDataDir.default())
        self.assertEqual(result.total_cost, 0.0)
        self.assertEqual(result.efficiency_ratio, 0.0)
        self.assertEqual(result.by_session, [])
        self.assertEqual(result.by_model, [])

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_mixed_event_types(self, mock_reader_cls):
        # api_request, api_error, tool_result, user_prompt in same record
        api_event = _make_api_request_event("sess-1", input_tokens=1000)
        err_event = _make_error_event("sess-1")
        tool_event = _make_tool_event("sess-1")
        prompt_event = _make_prompt_event("sess-1")
        record = _make_events_record([api_event, err_event, tool_event, prompt_event])
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_all_costs(data_dir=OTLPDataDir.default())
        # Only api_request contributes to api_calls/costs
        self.assertEqual(result.total_api_calls, 1)
        # Session perf should have error_count=1 and tool_calls=1
        self.assertEqual(len(result.by_session), 1)
        perf = result.by_session[0].perf
        self.assertIsNotNone(perf)
        self.assertEqual(perf.error_count, 1)
        self.assertEqual(perf.tool_calls, 1)
        self.assertEqual(perf.prompt_count, 1)


# ---------------------------------------------------------------------------
# get_daily_costs — integration with mocked OTLPReader
# ---------------------------------------------------------------------------


class TestGetDailyCosts(unittest.TestCase):
    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_basic_daily_aggregation(self, mock_reader_cls):
        dt1 = _utc(2026, 7, 1, 10)
        dt2 = _utc(2026, 7, 2, 10)
        r1 = _make_events_record(
            [
                _make_api_request_event(
                    "s1", model="claude-haiku-4-5", input_tokens=1_000_000, output_tokens=0, dt=dt1
                ),
            ]
        )
        r2 = _make_events_record(
            [
                _make_api_request_event(
                    "s2", model="claude-haiku-4-5", input_tokens=0, output_tokens=1_000_000, dt=dt2
                ),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [r1, r2]
        from telemetry.otel.reader import OTLPDataDir

        result = get_daily_costs(data_dir=OTLPDataDir.default())
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].date, "2026-07-01")
        self.assertAlmostEqual(result[0].cost, 1.0, places=4)  # $1/M input for haiku
        self.assertEqual(result[1].date, "2026-07-02")
        self.assertAlmostEqual(result[1].cost, 5.0, places=4)  # $5/M output for haiku

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_sorted_by_date_ascending(self, mock_reader_cls):
        # Feed events in reverse order (later date first) so sorting is actually exercised
        dt1 = _utc(2026, 7, 3)
        dt2 = _utc(2026, 7, 1)
        r1 = _make_events_record([_make_api_request_event("s1", dt=dt1)])
        r2 = _make_events_record([_make_api_request_event("s2", dt=dt2)])
        mock_reader_cls.return_value.read_events.return_value = [r1, r2]
        from telemetry.otel.reader import OTLPDataDir

        result = get_daily_costs(data_dir=OTLPDataDir.default())
        dates = [d.date for d in result]
        self.assertEqual(dates, ["2026-07-01", "2026-07-03"])

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_same_day_requests_summed(self, mock_reader_cls):
        dt = _utc(2026, 7, 1)
        record = _make_events_record(
            [
                _make_api_request_event("s1", input_tokens=500_000, dt=dt),
                _make_api_request_event("s2", input_tokens=500_000, dt=dt),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_daily_costs(data_dir=OTLPDataDir.default())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].api_calls, 2)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_empty_events_empty_list(self, mock_reader_cls):
        mock_reader_cls.return_value.read_events.return_value = []
        from telemetry.otel.reader import OTLPDataDir

        result = get_daily_costs(data_dir=OTLPDataDir.default())
        self.assertEqual(result, [])

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_since_string_filters_events(self, mock_reader_cls):
        # Use "99999d" window — always includes 2026 fixture regardless of wall-clock
        dt_recent = _utc(2026, 7, 1)
        record = _make_events_record(
            [
                _make_api_request_event("s1", dt=dt_recent),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_daily_costs(data_dir=OTLPDataDir.default(), since="99999d")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].date, "2026-07-01")

    @mock.patch("telemetry.otel.analytics.cost.OTLPDataDir")
    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_no_data_dir_uses_from_env(self, mock_reader_cls, mock_data_dir_cls):
        mock_data_dir_cls.from_env.return_value = mock.MagicMock()
        mock_reader_cls.return_value.read_events.return_value = []
        get_daily_costs()
        mock_data_dir_cls.from_env.assert_called_once()

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_daily_cost_includes_token_fields(self, mock_reader_cls):
        record = _make_events_record(
            [
                _make_api_request_event(
                    "s1",
                    input_tokens=100,
                    output_tokens=50,
                    cache_creation_tokens=20,
                    cache_read_tokens=300,
                    dt=_utc(2026, 7, 1),
                ),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_daily_costs(data_dir=OTLPDataDir.default())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].input_tokens, 100)
        self.assertEqual(result[0].output_tokens, 50)
        self.assertEqual(result[0].cache_creation_tokens, 20)
        self.assertEqual(result[0].cache_read_tokens, 300)


# ---------------------------------------------------------------------------
# get_model_performance — integration with mocked OTLPReader
# ---------------------------------------------------------------------------


class TestGetModelPerformance(unittest.TestCase):
    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_basic_model_performance(self, mock_reader_cls):
        record = _make_events_record(
            [
                _make_api_request_event(
                    "s1",
                    model="claude-haiku-4-5",
                    input_tokens=1_000_000,
                    output_tokens=0,
                    duration_ms=500.0,
                ),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        self.assertEqual(len(result), 1)
        perf = result[0]
        self.assertEqual(perf.model_name, "claude-haiku-4-5")
        self.assertEqual(perf.api_calls, 1)
        self.assertAlmostEqual(perf.avg_latency_ms, 500.0, places=1)
        self.assertAlmostEqual(perf.p95_latency_ms, 500.0, places=1)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_cost_prices_cache_writes_and_reads(self, mock_reader_cls):
        # Same formula as get_all_costs: cache writes at 1.25x input, cache
        # reads at 0.1x input. It once billed writes at 1x and dropped reads.
        record = _make_events_record(
            [
                _make_api_request_event(
                    "s1",
                    model="claude-haiku-4-5",
                    input_tokens=1_000_000,
                    output_tokens=1_000_000,
                    cache_creation_tokens=1_000_000,
                    cache_read_tokens=1_000_000,
                ),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        perf = result[0]
        # haiku-4-5: $1 input + $5 output + $1.25 cache writes + $0.10 cache reads
        expected_cost = 1.0 + 5.0 + 1.25 + 0.1
        self.assertAlmostEqual(perf.cost, expected_cost, places=4)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_sorted_by_model_name(self, mock_reader_cls):
        # Feed models in reverse-sorted order (sonnet before haiku) to exercise sort
        record = _make_events_record(
            [
                _make_api_request_event("s1", model="claude-sonnet-4-6"),
                _make_api_request_event("s1", model="claude-haiku-4-5"),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        model_names = [p.model_name for p in result]
        self.assertEqual(model_names, ["claude-haiku-4-5", "claude-sonnet-4-6"])

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_error_rate_zero_when_no_errors(self, mock_reader_cls):
        record = _make_events_record(
            [
                _make_api_request_event("s1", model="claude-haiku-4-5"),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        self.assertEqual(result[0].error_count, 0)
        self.assertEqual(result[0].error_rate, 0.0)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_error_attribution_proportional(self, mock_reader_cls):
        # Session s1 with 2 api calls for the SAME model (claude-haiku-4-5) + 1 error.
        # proportion = 2/2 = 1.0, round(1 * 1.0) = 1, so exactly 1 error is attributed.
        e1 = _make_api_request_event("s1", model="claude-haiku-4-5", dt=_utc(2026, 7, 1, 9))
        e2 = _make_api_request_event("s1", model="claude-haiku-4-5", dt=_utc(2026, 7, 1, 10))
        err = _make_error_event("s1")
        record = _make_events_record([e1, e2, err])
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        # Exactly one ModelPerformance result for claude-haiku-4-5
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].model_name, "claude-haiku-4-5")
        # 2 api calls, 1 error attributed deterministically
        self.assertEqual(result[0].api_calls, 2)
        self.assertEqual(result[0].error_count, 1)
        # error_rate is one error over two calls, i.e. one half
        self.assertAlmostEqual(result[0].error_rate, 0.5, places=6)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_empty_api_calls_no_divide_by_zero(self, mock_reader_cls):
        # Events with no api_request body — only errors, so model_data is empty
        # But we can also check with empty events
        mock_reader_cls.return_value.read_events.return_value = []
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        # No division error
        self.assertEqual(result, [])

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_errors_without_api_requests_returns_empty(self, mock_reader_cls):
        # Session has api_error events but ZERO api_request events.
        # model_mix is empty so the attribution guard (perf.model_mix) is falsy —
        # no errors attributed, model_data stays empty, result is [].
        record = _make_events_record([_make_error_event("s1")])
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        self.assertEqual(result, [])

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_avg_latency_across_multiple_calls(self, mock_reader_cls):
        record = _make_events_record(
            [
                _make_api_request_event("s1", model="claude-haiku-4-5", duration_ms=100.0),
                _make_api_request_event("s1", model="claude-haiku-4-5", duration_ms=300.0),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        self.assertAlmostEqual(result[0].avg_latency_ms, 200.0, places=1)

    @mock.patch("telemetry.otel.analytics.cost.OTLPDataDir")
    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_no_data_dir_uses_from_env(self, mock_reader_cls, mock_data_dir_cls):
        mock_data_dir_cls.from_env.return_value = mock.MagicMock()
        mock_reader_cls.return_value.read_events.return_value = []
        get_model_performance()
        mock_data_dir_cls.from_env.assert_called_once()

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_since_string_parsing(self, mock_reader_cls):
        # "99999d" window always includes 2026 fixture regardless of wall-clock
        record = _make_events_record(
            [
                _make_api_request_event("s1", model="claude-haiku-4-5", dt=_utc(2026, 7, 15)),
            ]
        )
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default(), since="99999d")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].model_name, "claude-haiku-4-5")
        self.assertEqual(result[0].api_calls, 1)

    @mock.patch("telemetry.otel.analytics.cost.OTLPReader")
    def test_no_duration_ms_skipped_in_latencies(self, mock_reader_cls):
        # Event with duration_ms=None should not contribute to latency list
        # Build a special event with no duration_ms attribute
        ts_nano = _nano(_utc(2026, 7, 1))
        event_no_dur = OTLPEvent(
            time_unix_nano=ts_nano,
            observed_time_unix_nano=ts_nano,
            body="api_request",
            attributes=[
                _attr("session.id", "sess-nodur"),
                _attr("model", "claude-haiku-4-5"),
                _attr("input_tokens", "100"),
                _attr("output_tokens", "50"),
                _attr("cache_creation_tokens", "0"),
                _attr("cache_read_tokens", "0"),
                # No duration_ms attribute
            ],
        )
        record = _make_events_record([event_no_dur])
        mock_reader_cls.return_value.read_events.return_value = [record]
        from telemetry.otel.reader import OTLPDataDir

        result = get_model_performance(data_dir=OTLPDataDir.default())
        self.assertEqual(len(result), 1)
        # avg_latency_ms and p95 should both be 0 when no duration data
        self.assertEqual(result[0].avg_latency_ms, 0.0)
        self.assertEqual(result[0].p95_latency_ms, 0.0)


if __name__ == "__main__":
    unittest.main()
