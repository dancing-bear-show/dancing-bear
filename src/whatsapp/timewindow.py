"""UTC --since/--until parsing to an Apple-epoch window for WhatsApp commands.

Accepted forms: a relative ``<n>h|d|w`` (now minus that), an ISO date or
datetime (naive treated as UTC). A date-only ``until`` means the end of that
day, stored as an exclusive bound at the next 00:00 UTC. ``start`` is
inclusive, ``end`` exclusive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from core.cli_errors import UsageError
from core.date_utils import now_utc, parse_iso_utc_strict, parse_window
from whatsapp.search import apple_from_datetime

_RELATIVE_RE = re.compile(r"\d+[hdw]")
_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FRACTION_RE = re.compile(r"\.\d+Z$")
ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"
_ISO_FRACTION_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"
_OPEN_LABEL = "all"


@dataclass(frozen=True)
class TimeWindow:
    """A half-open ``[start, end)`` window in Apple-epoch seconds; ``None`` is open."""

    start: float | None
    end: float | None
    since_iso: str
    until_iso: str
    since_relative: bool = False
    until_relative: bool = False

    def sql_conditions(self, column: str) -> tuple[list[str], list[float]]:
        """WHERE fragments and params bounding ``column``; ``column`` is a code constant."""
        conds: list[str] = []
        params: list[float] = []
        if self.start is not None:
            conds.append(f"{column} >= ?")
            params.append(self.start)
        if self.end is not None:
            conds.append(f"{column} < ?")
            params.append(self.end)
        return conds, params

    def label(self) -> str:
        """Filename-safe label of the UTC instants, e.g. '20240101T000000Z_all'.

        A relative bound (``7d`` = now minus 7 days) is labelled to whole seconds,
        so repeating the command does not name a new file per microsecond; the SQL
        bound and the payload keep the exact instant.
        """
        since = _bound_label(self.since_iso, whole_seconds=self.since_relative)
        until = _bound_label(self.until_iso, whole_seconds=self.until_relative)
        return f"{since}_{until}"


def _bound_label(iso: str, *, whole_seconds: bool = False) -> str:
    """The instant without ``-``/``:`` separators; ``all`` for an open bound."""
    if whole_seconds:
        iso = _FRACTION_RE.sub("Z", iso)
    return iso.replace("-", "").replace(":", "") or _OPEN_LABEL


def _parse_relative(value: str, now: datetime) -> datetime:
    try:
        return now - parse_window(value)
    except (OverflowError, ValueError) as exc:
        raise UsageError(f"time window {value!r} is out of range") from exc


def _parse_absolute(value: str, *, is_until: bool) -> datetime:
    """ISO date/datetime to UTC; a date-only ``until`` becomes the next midnight."""
    try:
        parsed = parse_iso_utc_strict(value)
    except ValueError as exc:
        raise UsageError(
            f"invalid time value {value!r}: use ISO date/datetime or <n>h|d|w"
        ) from exc
    except OverflowError as exc:  # offset conversion past the datetime range
        raise UsageError(f"time value {value!r} is out of range") from exc
    if is_until and _DATE_ONLY_RE.fullmatch(value):
        try:
            parsed += timedelta(days=1)
        except OverflowError as exc:
            raise UsageError(f"time value {value!r} is out of range") from exc
    return parsed


def _parse_bound(value: str | None, now: datetime, *, is_until: bool) -> datetime | None:
    """One bound to a UTC datetime. Order: relative, all-digit rejected, ISO."""
    text = (value or "").strip()
    if not text:
        return None
    lowered = text.lower()
    if _RELATIVE_RE.fullmatch(lowered):
        return _parse_relative(lowered, now)
    if text.isdigit():
        raise UsageError(
            f"ambiguous time value {text!r}: use <n>h|d|w or an ISO date such as 2024-01-31"
        )
    return _parse_absolute(text, is_until=is_until)


def _is_relative(value: str | None) -> bool:
    return bool(_RELATIVE_RE.fullmatch((value or "").strip().lower()))


def _format_iso(dt: datetime | None) -> str:
    """UTC instant text; fractional seconds are kept so bounds round-trip exactly."""
    if dt is None:
        return ""
    utc = dt.astimezone(UTC)
    return utc.strftime(_ISO_FRACTION_FMT if utc.microsecond else ISO_FMT)


def parse_time_window(
    since: str | None,
    until: str | None,
    *,
    now: datetime | None = None,
    require_since: bool = False,
) -> TimeWindow:
    """Resolve ``since``/``until`` to a TimeWindow; raises UsageError on bad input.

    ``now`` is injectable for tests. ``start >= end`` is rejected rather than
    treated as an empty or unbounded window.
    """
    if require_since and not (since or "").strip():
        raise UsageError("--since is required")
    anchor = now or now_utc()
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=UTC)
    start = _parse_bound(since, anchor, is_until=False)
    end = _parse_bound(until, anchor, is_until=True)
    if start is not None and end is not None and start >= end:
        raise UsageError(f"empty time window: {_format_iso(start)} >= {_format_iso(end)}")
    return TimeWindow(
        start=apple_from_datetime(start) if start is not None else None,
        end=apple_from_datetime(end) if end is not None else None,
        since_iso=_format_iso(start),
        until_iso=_format_iso(end),
        since_relative=_is_relative(since),
        until_relative=_is_relative(until),
    )
