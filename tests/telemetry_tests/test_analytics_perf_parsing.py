"""Tests for telemetry/otel/analytics/perf.py: token-attribute parsing and the
per-event processors (api request, api error, tool result)."""

import unittest

from telemetry.otel.analytics.perf import (
    _parse_token_attribute,
    _process_api_error,
    _process_api_request,
    _process_tool_result,
)
from telemetry.otel.models import OTLPEvent
from tests.telemetry_tests.analytics_perf_helpers import _attr, _fresh_acc, _make_event

# ---------------------------------------------------------------------------
# _parse_token_attribute
# ---------------------------------------------------------------------------


class TestParseTokenAttribute(unittest.TestCase):
    def _event_dict(self) -> dict:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_read_tokens": 0,
        }

    def test_input_tokens_parsed(self):
        d = self._event_dict()
        _parse_token_attribute(_attr("input_tokens", string_value="42"), d)
        self.assertEqual(d["input_tokens"], 42)

    def test_output_tokens_parsed(self):
        d = self._event_dict()
        _parse_token_attribute(_attr("output_tokens", string_value="10"), d)
        self.assertEqual(d["output_tokens"], 10)

    def test_cache_creation_tokens_parsed(self):
        d = self._event_dict()
        _parse_token_attribute(_attr("cache_creation_tokens", string_value="5"), d)
        self.assertEqual(d["cache_creation_tokens"], 5)

    def test_cache_read_tokens_parsed(self):
        d = self._event_dict()
        _parse_token_attribute(_attr("cache_read_tokens", string_value="99"), d)
        self.assertEqual(d["cache_read_tokens"], 99)

    def test_float_string_truncated_to_int(self):
        """Values like "100.0" should coerce via int(float(...))."""
        d = self._event_dict()
        _parse_token_attribute(_attr("input_tokens", string_value="100.9"), d)
        self.assertEqual(d["input_tokens"], 100)

    def test_unrecognized_key_is_noop(self):
        d = self._event_dict()
        _parse_token_attribute(_attr("total_tokens", string_value="500"), d)
        # None of the recognized keys should have changed
        self.assertEqual(d["input_tokens"], 0)
        self.assertEqual(d["output_tokens"], 0)

    def test_invalid_value_does_not_raise(self):
        d = self._event_dict()
        _parse_token_attribute(_attr("input_tokens", string_value="not_a_number"), d)
        # Should silently leave value unchanged
        self.assertEqual(d["input_tokens"], 0)

    def test_none_value_does_not_raise(self):
        """OTLPValue with no data yields empty string from as_str(); int(float('')) raises."""
        d = self._event_dict()
        _parse_token_attribute(_attr("input_tokens"), d)
        self.assertEqual(d["input_tokens"], 0)


# ---------------------------------------------------------------------------
# _process_api_request
# ---------------------------------------------------------------------------


class TestProcessApiRequest(unittest.TestCase):
    def _make_api_event(
        self,
        model: str = "claude-sonnet-4-6",
        duration_ms: float | None = 250.0,
        terminal: str | None = None,
        input_tokens: int = 10,
        output_tokens: int = 5,
    ) -> OTLPEvent:
        attrs = [
            _attr("model", string_value=model),
            _attr("input_tokens", string_value=str(input_tokens)),
            _attr("output_tokens", string_value=str(output_tokens)),
        ]
        if duration_ms is not None:
            attrs.append(_attr("duration_ms", double_value=duration_ms))
        if terminal is not None:
            attrs.append(_attr("terminal.type", string_value=terminal))
        return _make_event("claude_code.api_request", attrs)

    def test_appends_event_dict(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        event = self._make_api_event()
        _process_api_request(event, "sess1", acc, reqs)
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["session_id"], "sess1")
        self.assertEqual(reqs[0]["model"], "claude-sonnet-4-6")

    def test_token_fields_populated(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        event = self._make_api_event(input_tokens=100, output_tokens=50)
        _process_api_request(event, "s1", acc, reqs)
        self.assertEqual(reqs[0]["input_tokens"], 100)
        self.assertEqual(reqs[0]["output_tokens"], 50)

    def test_api_calls_incremented(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(), "s1", acc, reqs)
        self.assertEqual(acc["api_calls"], 1)

    def test_model_mix_updated(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(model="claude-opus-4-5"), "s1", acc, reqs)
        self.assertEqual(acc["model_mix"]["claude-opus-4-5"], 1)

    def test_model_fallback_to_unknown_when_absent(self):
        attrs = [_attr("input_tokens", string_value="5")]
        event = _make_event("claude_code.api_request", attrs)
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(event, "s1", acc, reqs)
        self.assertEqual(reqs[0]["model"], "unknown")

    def test_terminal_type_set_when_present(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(terminal="iTerm.app"), "s1", acc, reqs)
        self.assertEqual(acc["terminal_type"], "iTerm.app")

    def test_terminal_type_not_set_when_absent(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(terminal=None), "s1", acc, reqs)
        self.assertEqual(acc["terminal_type"], "")

    def test_terminal_type_not_set_when_empty_string(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(terminal=""), "s1", acc, reqs)
        self.assertEqual(acc["terminal_type"], "")

    def test_positive_duration_appended_to_latencies(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(duration_ms=500.0), "s1", acc, reqs)
        self.assertEqual(acc["api_latencies"], [500.0])

    def test_zero_duration_not_appended(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(duration_ms=0.0), "s1", acc, reqs)
        self.assertEqual(acc["api_latencies"], [])

    def test_negative_duration_not_appended(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(duration_ms=-1.0), "s1", acc, reqs)
        self.assertEqual(acc["api_latencies"], [])

    def test_missing_duration_not_appended(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(duration_ms=None), "s1", acc, reqs)
        self.assertEqual(acc["api_latencies"], [])

    def test_duration_ms_in_event_dict(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        _process_api_request(self._make_api_event(duration_ms=123.0), "s1", acc, reqs)
        self.assertEqual(reqs[0]["duration_ms"], 123.0)

    def test_timestamp_in_event_dict(self):
        acc = _fresh_acc()
        reqs: list[dict] = []
        event = self._make_api_event()
        _process_api_request(event, "s1", acc, reqs)
        self.assertIsNotNone(reqs[0]["timestamp"])


# ---------------------------------------------------------------------------
# _process_api_error
# ---------------------------------------------------------------------------


class TestProcessApiError(unittest.TestCase):
    def _make_error_event(self, status_code: str | None = "429") -> OTLPEvent:
        attrs = []
        if status_code is not None:
            attrs.append(_attr("status_code", string_value=status_code))
        return _make_event("claude_code.api_error", attrs)

    def test_error_count_incremented(self):
        acc = _fresh_acc()
        _process_api_error(self._make_error_event(), acc)
        self.assertEqual(acc["error_count"], 1)

    def test_error_count_accumulates(self):
        acc = _fresh_acc()
        _process_api_error(self._make_error_event("500"), acc)
        _process_api_error(self._make_error_event("500"), acc)
        self.assertEqual(acc["error_count"], 2)

    def test_status_code_keyed_in_dict(self):
        acc = _fresh_acc()
        _process_api_error(self._make_error_event("429"), acc)
        self.assertEqual(acc["error_status_codes"]["429"], 1)

    def test_multiple_status_codes_tracked_separately(self):
        acc = _fresh_acc()
        _process_api_error(self._make_error_event("429"), acc)
        _process_api_error(self._make_error_event("500"), acc)
        _process_api_error(self._make_error_event("429"), acc)
        self.assertEqual(acc["error_status_codes"]["429"], 2)
        self.assertEqual(acc["error_status_codes"]["500"], 1)

    def test_missing_status_code_falls_back_to_unknown(self):
        acc = _fresh_acc()
        _process_api_error(self._make_error_event(status_code=None), acc)
        self.assertEqual(acc["error_status_codes"]["unknown"], 1)


# ---------------------------------------------------------------------------
# _process_tool_result
# ---------------------------------------------------------------------------


class TestProcessToolResult(unittest.TestCase):
    def _make_tool_event(
        self, tool_name: str | None = "Bash", success: str | bool | None = "true"
    ) -> OTLPEvent:
        attrs = []
        if tool_name is not None:
            attrs.append(_attr("tool_name", string_value=tool_name))
        if success is not None:
            if isinstance(success, bool):
                attrs.append(_attr("success", bool_value=success))
            else:
                attrs.append(_attr("success", string_value=success))
        return _make_event("claude_code.tool_result", attrs)

    def test_tool_calls_incremented(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(), acc)
        self.assertEqual(acc["tool_calls"], 1)

    def test_tool_usage_keyed_by_name(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(tool_name="Read"), acc)
        self.assertEqual(acc["tool_usage"]["Read"], 1)

    def test_missing_tool_name_falls_back_to_unknown(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(tool_name=None), acc)
        self.assertEqual(acc["tool_usage"]["unknown"], 1)

    def test_success_true_string_no_failure(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(success="true"), acc)
        self.assertEqual(acc["tool_failures"], 0)

    def test_success_true_bool_no_failure(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(success=True), acc)
        self.assertEqual(acc["tool_failures"], 0)

    def test_success_false_string_lowercase_counts_as_failure(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(success="false"), acc)
        self.assertEqual(acc["tool_failures"], 1)

    def test_success_false_string_titlecase_counts_as_failure(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(success="False"), acc)
        self.assertEqual(acc["tool_failures"], 1)

    def test_success_false_bool_counts_as_failure(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(success=False), acc)
        self.assertEqual(acc["tool_failures"], 1)

    def test_multiple_tools_tracked(self):
        acc = _fresh_acc()
        _process_tool_result(self._make_tool_event(tool_name="Read"), acc)
        _process_tool_result(self._make_tool_event(tool_name="Read"), acc)
        _process_tool_result(self._make_tool_event(tool_name="Bash"), acc)
        self.assertEqual(acc["tool_usage"]["Read"], 2)
        self.assertEqual(acc["tool_usage"]["Bash"], 1)
        self.assertEqual(acc["tool_calls"], 3)


if __name__ == "__main__":
    unittest.main()
