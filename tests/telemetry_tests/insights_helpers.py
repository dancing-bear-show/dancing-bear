"""Shared event/session builders and constants for the insights test modules."""

from __future__ import annotations

import itertools
from datetime import timedelta

from telemetry.models import SessionEvent
from telemetry.providers.transcript_billing import BilledSession
from tests.telemetry_tests.test_transcript_billed_sessions import NOW

__all__ = [
    "DAYS",
    "MAIN_PATH",
    "SINCE",
    "api_evt",
    "by_key",
    "grep_evt",
    "session",
    "tool_evt",
]


DAYS = 7
SINCE = NOW - timedelta(days=DAYS)
MAIN_PATH = "/Users/me/project"


_SEQ = itertools.count(1)


def tool_evt(
    name: str | None,
    tool_input: dict | None = None,
    *,
    cost: float = 0.1,
    age: timedelta = timedelta(days=1),
    session_id: str = "s1",
) -> SessionEvent:
    return SessionEvent(
        timestamp=NOW - age,
        event_type="tool_use",
        sequence=next(_SEQ),
        session_id=session_id,
        tool_name=name,
        tool_input=tool_input,
        cost_usd=cost,
    )


def api_evt(
    *,
    cost: float = 1.0,
    model: str | None = "claude-sonnet-4-6",
    age: timedelta = timedelta(days=1),
    input_tokens: int = 100,
    output_tokens: int = 10,
    cache_read: int = 5,
    cache_creation: int = 2,
) -> SessionEvent:
    return SessionEvent(
        timestamp=NOW - age,
        event_type="api_request",
        sequence=next(_SEQ),
        session_id="s1",
        model=model,
        cost_usd=cost,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_creation_tokens=cache_creation,
    )


def session(
    events: list[SessionEvent],
    *,
    billed: list[SessionEvent] | None = None,
    project_path: str = MAIN_PATH,
    session_id: str = "s1",
) -> BilledSession:
    return BilledSession(
        session_id=session_id,
        project_path=project_path,
        events=events,
        billed_events=list(events) if billed is None else billed,
    )


def by_key(rows: list) -> dict:
    return {r.key: r for r in rows}


def grep_evt(**kwargs) -> SessionEvent:
    return tool_evt("Bash", {"command": "grep -r foo ."}, **kwargs)
