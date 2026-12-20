"""Shared builders for the telemetry perf-analytics test modules."""

from telemetry.otel.analytics.perf import _new_perf_accumulator
from telemetry.otel.models import OTLPAttribute, OTLPEvent, OTLPValue

__all__ = ["_TS_2026_NANO", "_attr", "_fresh_acc", "_make_event"]


def _attr(
    key: str,
    string_value: str | None = None,
    int_value: int | None = None,
    double_value: float | None = None,
    bool_value: bool | None = None,
) -> OTLPAttribute:
    """Build a real OTLPAttribute with a typed value."""
    return OTLPAttribute(
        key=key,
        value=OTLPValue(
            string_value=string_value,
            int_value=int_value,
            double_value=double_value,
            bool_value=bool_value,
        ),
    )


# Unix nano for a known UTC moment: 2026-01-01 00:00:00 UTC
_TS_2026_NANO = 1_767_225_600_000_000_000


def _make_event(
    body: str, attrs: list[OTLPAttribute] | None = None, time_nano: int = _TS_2026_NANO
) -> OTLPEvent:
    """Build a real OTLPEvent with the given body and attributes."""
    return OTLPEvent(
        time_unix_nano=time_nano,
        observed_time_unix_nano=time_nano,
        body=body,
        attributes=attrs or [],
    )


def _fresh_acc() -> dict:
    return _new_perf_accumulator()
