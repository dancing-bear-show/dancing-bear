"""Fake GoogleCalendarService and API event builders for the GoogleCalendarProvider tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = ["_FakeSvc"]


# ---------------------------------------------------------------------------
# Fake GoogleCalendarService
# ---------------------------------------------------------------------------


@dataclass
class _FakeSvc:
    """Minimal fake satisfying GoogleCalendarService's interface."""

    events: list[dict[str, Any]] = field(default_factory=list)
    inserted: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    _insert_result: dict[str, Any] = field(default_factory=dict)
    # If set, returned by get_calendar_timezone(); None simulates a lookup failure.
    _calendar_tz: str | None = None

    def list_events(self, calendar_id: str, time_min: str, time_max: str) -> list[dict[str, Any]]:  # NOSONAR S1172 - mirrors the real service signature  # fmt: skip
        return list(self.events)

    def insert_event(self, calendar_id: str, body: dict[str, Any]) -> dict[str, Any]:
        self.inserted.append((calendar_id, body))
        result = {"id": "new_ev_1", "summary": body.get("summary", "")}
        result.update(self._insert_result)
        return result

    def get_calendar_timezone(self, calendar_id: str) -> str | None:  # NOSONAR S1172 - mirrors the real service signature  # fmt: skip
        return self._calendar_tz
