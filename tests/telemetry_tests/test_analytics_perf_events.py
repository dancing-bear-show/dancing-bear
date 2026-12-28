"""Tests for telemetry/otel/analytics/perf.py: accumulator creation, session-id
lookup, user-prompt processing, event dispatch and event extraction."""

import unittest
from datetime import UTC, datetime

from telemetry.otel.analytics.perf import (
    _dispatch_event,
    _extract_all_events,
    _new_perf_accumulator,
    _process_user_prompt,
    get_session_id,
)
from telemetry.otel.models import OTLPEvent, OTLPEventsRecord, OTLPResource
from tests.telemetry_tests.analytics_perf_helpers import (
    _TS_2026_NANO,
    _attr,
    _fresh_acc,
    _make_event,
)

_TS_2026 = datetime(2026, 1, 1, tzinfo=UTC)


# A slightly earlier timestamp for cutoff tests
_TS_2025_NANO = 1_735_689_600_000_000_000  # 2025-01-01 00:00:00 UTC


def _make_resource() -> OTLPResource:
    return OTLPResource(service_name="test", service_version="0.0.1")


def _make_record(events: list[OTLPEvent]) -> OTLPEventsRecord:
    """Wrap events in a real OTLPEventsRecord."""
    return OTLPEventsRecord(
        resource=_make_resource(),
        scope_name="test",
        log_records=events,
    )


# ---------------------------------------------------------------------------
# _new_perf_accumulator
# ---------------------------------------------------------------------------


class TestNewPerfAccumulator(unittest.TestCase):
    def test_returns_dict_with_all_expected_keys(self):
        acc = _new_perf_accumulator()
        expected_keys = {
            "error_count",
            "error_status_codes",
            "tool_calls",
            "tool_failures",
            "api_latencies",
            "prompt_count",
            "api_calls",
            "model_mix",
            "terminal_type",
            "tool_usage",
        }
        self.assertEqual(set(acc.keys()), expected_keys)

    def test_numeric_fields_start_at_zero(self):
        acc = _new_perf_accumulator()
        self.assertEqual(acc["error_count"], 0)
        self.assertEqual(acc["tool_calls"], 0)
        self.assertEqual(acc["tool_failures"], 0)
        self.assertEqual(acc["prompt_count"], 0)
        self.assertEqual(acc["api_calls"], 0)

    def test_list_fields_start_empty(self):
        acc = _new_perf_accumulator()
        self.assertEqual(acc["api_latencies"], [])

    def test_terminal_type_starts_empty_string(self):
        acc = _new_perf_accumulator()
        self.assertEqual(acc["terminal_type"], "")

    def test_dict_fields_are_defaultdict(self):
        acc = _new_perf_accumulator()
        # defaultdict allows zero-value access without KeyError
        _ = acc["model_mix"]["new_model"]
        self.assertEqual(acc["model_mix"]["new_model"], 0)

    def test_fresh_call_returns_independent_dicts(self):
        acc1 = _new_perf_accumulator()
        acc2 = _new_perf_accumulator()
        acc1["api_calls"] += 1
        self.assertEqual(acc2["api_calls"], 0)


# ---------------------------------------------------------------------------
# get_session_id
# ---------------------------------------------------------------------------


class TestGetSessionId(unittest.TestCase):
    def test_session_dot_id_preferred(self):
        event = _make_event(
            "body",
            [
                _attr("session.id", string_value="dotid-123"),
                _attr("session_id", string_value="underscoreid-456"),
            ],
        )
        self.assertEqual(get_session_id(event), "dotid-123")

    def test_falls_back_to_session_id_when_dot_absent(self):
        event = _make_event(
            "body",
            [
                _attr("session_id", string_value="underscoreid-456"),
            ],
        )
        self.assertEqual(get_session_id(event), "underscoreid-456")

    def test_falls_back_to_unknown_when_both_absent(self):
        event = _make_event("body", [])
        self.assertEqual(get_session_id(event), "unknown")

    def test_falls_back_to_unknown_when_both_empty(self):
        event = _make_event(
            "body",
            [
                _attr("session.id", string_value=""),
                _attr("session_id", string_value=""),
            ],
        )
        self.assertEqual(get_session_id(event), "unknown")


# ---------------------------------------------------------------------------
# _process_user_prompt
# ---------------------------------------------------------------------------


class TestProcessUserPrompt(unittest.TestCase):
    def test_prompt_count_incremented(self):
        acc = _fresh_acc()
        _process_user_prompt(acc)
        self.assertEqual(acc["prompt_count"], 1)

    def test_prompt_count_accumulates(self):
        acc = _fresh_acc()
        _process_user_prompt(acc)
        _process_user_prompt(acc)
        _process_user_prompt(acc)
        self.assertEqual(acc["prompt_count"], 3)


# ---------------------------------------------------------------------------
# _dispatch_event / _EVENT_DISPATCH
# ---------------------------------------------------------------------------


class TestDispatchEvent(unittest.TestCase):
    def test_dispatches_api_request(self):
        event = _make_event(
            "claude_code.api_request",
            [
                _attr("model", string_value="claude-sonnet-4-6"),
            ],
        )
        acc = _fresh_acc()
        reqs: list[dict] = []
        _dispatch_event(event, "s1", acc, reqs)
        self.assertEqual(acc["api_calls"], 1)
        self.assertEqual(len(reqs), 1)

    def test_dispatches_api_error(self):
        event = _make_event(
            "claude_code.api_error",
            [
                _attr("status_code", string_value="500"),
            ],
        )
        acc = _fresh_acc()
        reqs: list[dict] = []
        _dispatch_event(event, "s1", acc, reqs)
        self.assertEqual(acc["error_count"], 1)

    def test_dispatches_tool_result(self):
        event = _make_event(
            "claude_code.tool_result",
            [
                _attr("tool_name", string_value="Bash"),
                _attr("success", string_value="true"),
            ],
        )
        acc = _fresh_acc()
        reqs: list[dict] = []
        _dispatch_event(event, "s1", acc, reqs)
        self.assertEqual(acc["tool_calls"], 1)

    def test_dispatches_user_prompt(self):
        event = _make_event("claude_code.user_prompt", [])
        acc = _fresh_acc()
        reqs: list[dict] = []
        _dispatch_event(event, "s1", acc, reqs)
        self.assertEqual(acc["prompt_count"], 1)

    def test_unknown_body_is_silent_noop(self):
        event = _make_event("claude_code.some_other_event", [])
        acc = _fresh_acc()
        reqs: list[dict] = []
        _dispatch_event(event, "s1", acc, reqs)
        # No accumulator fields should be mutated
        self.assertEqual(acc["api_calls"], 0)
        self.assertEqual(acc["error_count"], 0)
        self.assertEqual(acc["tool_calls"], 0)
        self.assertEqual(acc["prompt_count"], 0)
        self.assertEqual(reqs, [])

    def test_dispatch_uses_substring_matching(self):
        """Key in body check — "api_request" in "some.api_request.event" is True."""
        event = _make_event(
            "prefix.api_request.suffix",
            [
                _attr("model", string_value="claude-sonnet-4-6"),
            ],
        )
        acc = _fresh_acc()
        reqs: list[dict] = []
        _dispatch_event(event, "s1", acc, reqs)
        # Substring match means api_request handler fires
        self.assertEqual(acc["api_calls"], 1)


# ---------------------------------------------------------------------------
# _extract_all_events
# ---------------------------------------------------------------------------


class TestExtractAllEvents(unittest.TestCase):
    def _api_request_event(
        self, session_id: str = "s1", time_nano: int = _TS_2026_NANO
    ) -> OTLPEvent:
        return _make_event(
            "claude_code.api_request",
            [
                _attr("session.id", string_value=session_id),
                _attr("model", string_value="claude-sonnet-4-6"),
                _attr("input_tokens", string_value="10"),
                _attr("duration_ms", double_value=100.0),
            ],
            time_nano=time_nano,
        )

    def test_empty_input_returns_empty_structures(self):
        reqs, sessions = _extract_all_events([])
        self.assertEqual(reqs, [])
        self.assertEqual(sessions, {})

    def test_single_api_request_extracted(self):
        record = _make_record([self._api_request_event()])
        reqs, sessions = _extract_all_events([record])
        self.assertEqual(len(reqs), 1)
        self.assertIn("s1", sessions)
        self.assertEqual(sessions["s1"]["api_calls"], 1)

    def test_since_cutoff_excludes_older_events(self):
        old_event = self._api_request_event(time_nano=_TS_2025_NANO)
        new_event = self._api_request_event(time_nano=_TS_2026_NANO)
        record = _make_record([old_event, new_event])
        cutoff = datetime(2025, 6, 1, tzinfo=UTC)
        reqs, _ = _extract_all_events([record], since=cutoff)
        self.assertEqual(len(reqs), 1)

    def test_since_cutoff_at_exact_timestamp_included(self):
        event = self._api_request_event(time_nano=_TS_2026_NANO)
        record = _make_record([event])
        reqs, _ = _extract_all_events([record], since=_TS_2026)
        self.assertEqual(len(reqs), 1)

    def test_multiple_sessions_accumulate_separately(self):
        e1 = self._api_request_event(session_id="sess-a")
        e2 = self._api_request_event(session_id="sess-b")
        e3 = self._api_request_event(session_id="sess-a")
        record = _make_record([e1, e2, e3])
        reqs, sessions = _extract_all_events([record])
        self.assertIn("sess-a", sessions)
        self.assertIn("sess-b", sessions)
        self.assertEqual(sessions["sess-a"]["api_calls"], 2)
        self.assertEqual(sessions["sess-b"]["api_calls"], 1)
        self.assertEqual(len(reqs), 3)

    def test_multiple_records_processed(self):
        r1 = _make_record([self._api_request_event(session_id="s1")])
        r2 = _make_record([self._api_request_event(session_id="s2")])
        reqs, sessions = _extract_all_events([r1, r2])
        self.assertEqual(len(reqs), 2)
        self.assertIn("s1", sessions)
        self.assertIn("s2", sessions)

    def test_no_since_processes_all_events(self):
        old_event = self._api_request_event(time_nano=_TS_2025_NANO)
        new_event = self._api_request_event(time_nano=_TS_2026_NANO)
        record = _make_record([old_event, new_event])
        reqs, _ = _extract_all_events([record], since=None)
        self.assertEqual(len(reqs), 2)

    def test_returns_perf_sessions_dict(self):
        record = _make_record([self._api_request_event()])
        _reqs, sessions = _extract_all_events([record])
        self.assertIsInstance(sessions, dict)
        self.assertIn("s1", sessions)
        self.assertIsInstance(sessions["s1"], dict)


if __name__ == "__main__":
    unittest.main()
