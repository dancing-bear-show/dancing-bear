"""Tests for telemetry/otel/models.py OTLP dataclasses: OTLPEvent,
OTLPEventsRecord, OTLPSpan and OTLPSpansRecord."""

import unittest
from datetime import UTC, datetime

from telemetry.otel.models import (
    OTLPEvent,
    OTLPEventsRecord,
    OTLPSpan,
    OTLPSpansRecord,
)
from tests.telemetry_tests.otel_models_helpers import _attr_dict, _resource_dict

# ---------------------------------------------------------------------------
# OTLPEvent
# ---------------------------------------------------------------------------

_EVENT_NS = 1_700_000_000_000_000_000


def _event_dict_plain_body(body: str = "hello event") -> dict:
    return {
        "timeUnixNano": _EVENT_NS,
        "observedTimeUnixNano": _EVENT_NS + 1000,
        "body": body,
        "attributes": [_attr_dict("level", stringValue="INFO")],
    }


def _event_dict_wrapped_body(string_value: str = "wrapped body") -> dict:
    return {
        "timeUnixNano": _EVENT_NS,
        "observedTimeUnixNano": _EVENT_NS + 500,
        "body": {"stringValue": string_value},
        "attributes": [],
    }


class TestOTLPEventFromDict(unittest.TestCase):
    def test_plain_string_body(self):
        e = OTLPEvent.from_dict(_event_dict_plain_body("my message"))
        self.assertEqual(e.body, "my message")

    def test_dict_body_extracts_string_value(self):
        """body as dict with stringValue key must extract the inner string."""
        e = OTLPEvent.from_dict(_event_dict_wrapped_body("inner text"))
        self.assertEqual(e.body, "inner text")

    def test_dict_body_missing_string_value_gives_empty(self):
        e = OTLPEvent.from_dict(
            {
                "timeUnixNano": _EVENT_NS,
                "observedTimeUnixNano": _EVENT_NS,
                "body": {"otherKey": "ignored"},
            }
        )
        self.assertEqual(e.body, "")

    def test_time_unix_nano_set(self):
        e = OTLPEvent.from_dict(_event_dict_plain_body())
        self.assertEqual(e.time_unix_nano, _EVENT_NS)

    def test_attributes_parsed(self):
        e = OTLPEvent.from_dict(_event_dict_plain_body())
        self.assertEqual(len(e.attributes), 1)
        self.assertEqual(e.attributes[0].key, "level")

    def test_defaults_when_fields_missing(self):
        e = OTLPEvent.from_dict({})
        self.assertEqual(e.time_unix_nano, 0)
        self.assertEqual(e.observed_time_unix_nano, 0)
        self.assertEqual(e.body, "")
        self.assertEqual(e.attributes, [])


class TestOTLPEventTimestampAndGetAttr(unittest.TestCase):
    def setUp(self):
        self.event = OTLPEvent.from_dict(
            {
                "timeUnixNano": _EVENT_NS,
                "observedTimeUnixNano": _EVENT_NS,
                "body": "test",
                "attributes": [
                    _attr_dict("severity", stringValue="WARN"),
                    _attr_dict("count", doubleValue=3.0),
                ],
            }
        )

    def test_timestamp_is_utc_datetime(self):
        ts = self.event.timestamp
        self.assertIsInstance(ts, datetime)
        self.assertEqual(ts.tzinfo, UTC)
        # Ground-truth literal: nano_to_datetime(1_700_000_000_000_000_000) -> 2023-11-14T22:13:20Z
        self.assertEqual(ts, datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC))

    def test_get_attr_found(self):
        self.assertEqual(self.event.get_attr("severity"), "WARN")

    def test_get_attr_not_found(self):
        self.assertIsNone(self.event.get_attr("missing"))

    def test_get_attr_as_float_found(self):
        self.assertAlmostEqual(self.event.get_attr_as_float("count"), 3.0)

    def test_get_attr_as_float_not_found(self):
        self.assertIsNone(self.event.get_attr_as_float("missing"))


# ---------------------------------------------------------------------------
# OTLPEventsRecord
# ---------------------------------------------------------------------------


def _otlp_events_wrapper(service_name: str = "svc") -> dict:
    return {
        "resourceLogs": [
            {
                "resource": _resource_dict(_attr_dict("service.name", stringValue=service_name)),
                "scopeLogs": [
                    {
                        "scope": {"name": "log.scope"},
                        "logRecords": [_event_dict_plain_body("log line")],
                    }
                ],
            }
        ]
    }


def _simplified_events_dict(service_name: str = "svc") -> dict:
    return {
        "resource": _resource_dict(_attr_dict("service.name", stringValue=service_name)),
        "scopeLogs": [
            {
                "scope": {"name": "simple.log.scope"},
                "logRecords": [_event_dict_plain_body("simple log")],
            }
        ],
    }


class TestOTLPEventsRecordFromDict(unittest.TestCase):
    def test_otlp_wrapper_format(self):
        rec = OTLPEventsRecord.from_dict(_otlp_events_wrapper())
        self.assertEqual(rec.resource.service_name, "svc")
        self.assertEqual(rec.scope_name, "log.scope")
        self.assertEqual(len(rec.log_records), 1)
        self.assertEqual(rec.log_records[0].body, "log line")

    def test_otlp_wrapper_empty_resource_logs_list(self):
        """Empty resourceLogs: OTLP shape detected, empty record — no IndexError."""
        rec = OTLPEventsRecord.from_dict({"resourceLogs": []})
        self.assertEqual(rec.log_records, [])
        self.assertEqual(rec.scope_name, "")

    def test_simplified_format(self):
        rec = OTLPEventsRecord.from_dict(_simplified_events_dict())
        self.assertEqual(rec.resource.service_name, "svc")
        self.assertEqual(rec.scope_name, "simple.log.scope")
        self.assertEqual(len(rec.log_records), 1)
        self.assertEqual(rec.log_records[0].body, "simple log")

    def test_empty_dict_gives_empty_record(self):
        rec = OTLPEventsRecord.from_dict({})
        self.assertEqual(rec.log_records, [])
        self.assertEqual(rec.scope_name, "")

    def test_otlp_wrapper_empty_scope_logs_list_is_guarded(self):
        """resourceLogs present but scopeLogs=[] must not IndexError; yields empty record."""
        rec = OTLPEventsRecord.from_dict({"resourceLogs": [{"resource": {}, "scopeLogs": []}]})
        self.assertEqual(rec.log_records, [])
        self.assertEqual(rec.scope_name, "")


# ---------------------------------------------------------------------------
# OTLPSpan
# ---------------------------------------------------------------------------

_SPAN_START_NS = 1_700_000_000_000_000_000
_SPAN_END_NS = _SPAN_START_NS + 500_000_000  # 500 ms later


def _span_dict(
    name: str = "my.span",
    start_ns: int = _SPAN_START_NS,
    end_ns: int = _SPAN_END_NS,
    attrs=None,
) -> dict:
    d: dict = {
        "traceId": "abc123",
        "spanId": "def456",
        "name": name,
        "startTimeUnixNano": start_ns,
        "endTimeUnixNano": end_ns,
    }
    if attrs:
        d["attributes"] = attrs
    return d


class TestOTLPSpanFromDict(unittest.TestCase):
    def test_basic_parse(self):
        s = OTLPSpan.from_dict(_span_dict())
        self.assertEqual(s.trace_id, "abc123")
        self.assertEqual(s.span_id, "def456")
        self.assertEqual(s.name, "my.span")
        self.assertEqual(s.start_time_unix_nano, _SPAN_START_NS)
        self.assertEqual(s.end_time_unix_nano, _SPAN_END_NS)

    def test_attributes_parsed(self):
        s = OTLPSpan.from_dict(_span_dict(attrs=[_attr_dict("http.method", stringValue="GET")]))
        self.assertEqual(len(s.attributes), 1)
        self.assertEqual(s.attributes[0].key, "http.method")

    def test_defaults_when_fields_missing(self):
        s = OTLPSpan.from_dict({})
        self.assertEqual(s.trace_id, "")
        self.assertEqual(s.span_id, "")
        self.assertEqual(s.name, "")
        self.assertEqual(s.start_time_unix_nano, 0)
        self.assertEqual(s.end_time_unix_nano, 0)


class TestOTLPSpanProperties(unittest.TestCase):
    def setUp(self):
        self.span = OTLPSpan.from_dict(
            _span_dict(
                start_ns=_SPAN_START_NS,
                end_ns=_SPAN_END_NS,
                attrs=[_attr_dict("db.system", stringValue="postgres")],
            )
        )

    def test_duration_ms(self):
        # _SPAN_END_NS - _SPAN_START_NS = 500_000_000 ns = 500 ms
        self.assertAlmostEqual(self.span.duration_ms, 500.0, places=3)

    def test_start_timestamp_is_utc_datetime(self):
        ts = self.span.start_timestamp
        self.assertIsInstance(ts, datetime)
        self.assertEqual(ts.tzinfo, UTC)
        # Ground-truth literal: nano_to_datetime(1_700_000_000_000_000_000) -> 2023-11-14T22:13:20Z
        self.assertEqual(ts, datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC))

    def test_get_attr_found(self):
        self.assertEqual(self.span.get_attr("db.system"), "postgres")

    def test_get_attr_not_found(self):
        self.assertIsNone(self.span.get_attr("missing"))


# ---------------------------------------------------------------------------
# OTLPSpansRecord
# ---------------------------------------------------------------------------


def _otlp_spans_wrapper(service_name: str = "svc") -> dict:
    return {
        "resourceSpans": [
            {
                "resource": _resource_dict(_attr_dict("service.name", stringValue=service_name)),
                "scopeSpans": [
                    {
                        "spans": [_span_dict()],
                    }
                ],
            }
        ]
    }


def _simplified_spans_dict(service_name: str = "svc") -> dict:
    return {
        "resource": _resource_dict(_attr_dict("service.name", stringValue=service_name)),
        "scopeSpans": [
            {
                "spans": [_span_dict(name="simple.span")],
            }
        ],
    }


class TestOTLPSpansRecordFromDict(unittest.TestCase):
    def test_otlp_wrapper_format(self):
        rec = OTLPSpansRecord.from_dict(_otlp_spans_wrapper())
        self.assertEqual(rec.resource.service_name, "svc")
        self.assertEqual(len(rec.spans), 1)
        self.assertEqual(rec.spans[0].name, "my.span")

    def test_otlp_wrapper_empty_resource_spans_list(self):
        """Empty resourceSpans: OTLP shape detected, empty record — no IndexError."""
        rec = OTLPSpansRecord.from_dict({"resourceSpans": []})
        self.assertEqual(rec.spans, [])

    def test_simplified_format(self):
        rec = OTLPSpansRecord.from_dict(_simplified_spans_dict())
        self.assertEqual(rec.resource.service_name, "svc")
        self.assertEqual(len(rec.spans), 1)
        self.assertEqual(rec.spans[0].name, "simple.span")

    def test_empty_dict_gives_empty_record(self):
        rec = OTLPSpansRecord.from_dict({})
        self.assertEqual(rec.spans, [])

    def test_resource_attributes_accessible_on_spans(self):
        rec = OTLPSpansRecord.from_dict(_otlp_spans_wrapper(service_name="trace-svc"))
        self.assertEqual(rec.resource.service_name, "trace-svc")


if __name__ == "__main__":
    unittest.main()
