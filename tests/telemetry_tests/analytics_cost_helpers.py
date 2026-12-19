"""Shared fixture helpers for the test_analytics_cost split modules."""

from datetime import UTC, datetime

from telemetry.otel.models import (
    OTLPAttribute,
    OTLPEvent,
    OTLPEventsRecord,
    OTLPResource,
    OTLPValue,
)

# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------

_SESSION_ID_KEY = "session.id"


def _utc(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


def _nano(dt: datetime) -> int:
    """Convert a UTC datetime to Unix nanoseconds."""
    return int(dt.timestamp() * 1_000_000_000)


def _attr(key: str, value: str) -> OTLPAttribute:
    return OTLPAttribute(key=key, value=OTLPValue(string_value=value))


def _resource() -> OTLPResource:
    return OTLPResource(service_name="claude-code", service_version="1.0")


def _make_event(
    body: str,
    session_id: str,
    model: str = "claude-sonnet-4-6",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_creation_tokens: int = 0,
    cache_read_tokens: int = 0,
    duration_ms: float = 1000.0,
    dt: datetime | None = None,
) -> OTLPEvent:
    """Build a real OTLPEvent for api_request-style events."""
    if dt is None:
        dt = _utc(2026, 7, 1)
    ts_nano = _nano(dt)
    attrs = [
        _attr(_SESSION_ID_KEY, session_id),
        _attr("model", model),
        _attr("input_tokens", str(input_tokens)),
        _attr("output_tokens", str(output_tokens)),
        _attr("cache_creation_tokens", str(cache_creation_tokens)),
        _attr("cache_read_tokens", str(cache_read_tokens)),
        _attr("duration_ms", str(duration_ms)),
    ]
    return OTLPEvent(
        time_unix_nano=ts_nano,
        observed_time_unix_nano=ts_nano,
        body=body,
        attributes=attrs,
    )


def _make_api_request_event(
    session_id: str = "sess-1",
    model: str = "claude-sonnet-4-6",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_creation_tokens: int = 0,
    cache_read_tokens: int = 0,
    duration_ms: float = 1000.0,
    dt: datetime | None = None,
) -> OTLPEvent:
    return _make_event(
        body="api_request",
        session_id=session_id,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_tokens=cache_creation_tokens,
        cache_read_tokens=cache_read_tokens,
        duration_ms=duration_ms,
        dt=dt,
    )


def _make_error_event(
    session_id: str = "sess-1",
    status_code: str = "429",
    dt: datetime | None = None,
) -> OTLPEvent:
    if dt is None:
        dt = _utc(2026, 7, 1)
    ts_nano = _nano(dt)
    attrs = [
        _attr(_SESSION_ID_KEY, session_id),
        _attr("status_code", status_code),
    ]
    return OTLPEvent(
        time_unix_nano=ts_nano,
        observed_time_unix_nano=ts_nano,
        body="api_error",
        attributes=attrs,
    )


def _make_tool_event(
    session_id: str = "sess-1",
    tool_name: str = "Read",
    success: str = "true",
    dt: datetime | None = None,
) -> OTLPEvent:
    if dt is None:
        dt = _utc(2026, 7, 1)
    ts_nano = _nano(dt)
    attrs = [
        _attr(_SESSION_ID_KEY, session_id),
        _attr("tool_name", tool_name),
        _attr("success", success),
    ]
    return OTLPEvent(
        time_unix_nano=ts_nano,
        observed_time_unix_nano=ts_nano,
        body="tool_result",
        attributes=attrs,
    )


def _make_prompt_event(
    session_id: str = "sess-1",
    dt: datetime | None = None,
) -> OTLPEvent:
    if dt is None:
        dt = _utc(2026, 7, 1)
    ts_nano = _nano(dt)
    attrs = [_attr(_SESSION_ID_KEY, session_id)]
    return OTLPEvent(
        time_unix_nano=ts_nano,
        observed_time_unix_nano=ts_nano,
        body="user_prompt",
        attributes=attrs,
    )


def _make_events_record(events: list[OTLPEvent]) -> OTLPEventsRecord:
    return OTLPEventsRecord(
        resource=_resource(),
        scope_name="claude-code",
        log_records=events,
    )


def _make_api_request_dict(
    session_id: str = "sess-1",
    model: str = "claude-sonnet-4-6",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_creation_tokens: int = 0,
    cache_read_tokens: int = 0,
    timestamp: datetime | None = None,
    duration_ms: float | None = None,
) -> dict:
    """Build a raw api_request dict (as produced by _extract_all_events)."""
    return {
        "session_id": session_id,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_tokens": cache_creation_tokens,
        "cache_read_tokens": cache_read_tokens,
        "timestamp": timestamp or _utc(2026, 7, 1),
        "duration_ms": duration_ms,
    }
