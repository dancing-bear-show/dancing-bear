"""Blame, tips and compare aggregation over billed transcript sessions.

Pure and rich-free: no I/O and no printing. Callers pass ``BilledSession``
lists from ``TranscriptProvider.get_billed_sessions`` and format the rows.
"""

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from telemetry.blame import BlameEngine
from telemetry.classify import ClassifyEngine
from telemetry.models import SessionEvent
from telemetry.providers.transcript import BilledSession
from telemetry.tips import TipsEngine
from telemetry.tool_stats import build_tool_stats

BLAME_DIMENSIONS: tuple[str, ...] = ("tool", "repo", "workflow")
COMPARE_DIMENSIONS: tuple[str, ...] = ("period", "model")
MISSING_KEY: str = "(none)"

_WORKTREE_MARKER = "//claude/worktrees/"
_WORKFLOW_FLAG = "--workflow"

_KeyedEvents = list[tuple[str, SessionEvent]]


@dataclass(frozen=True)
class BlameRow:
    key: str
    calls: int
    cost: float
    avoidable_calls: int
    review_calls: int
    avoidable_cost: float
    review_cost: float


@dataclass(frozen=True)
class TipRow:
    severity: str
    waste_reason: str
    count: int
    cost_impact: float
    level: str
    name: str
    message: str
    fix_hint: str


@dataclass(frozen=True)
class CompareRow:
    key: str
    calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost: float


# ----------------------------------------------------------------------
# Key extraction
# ----------------------------------------------------------------------


def _split_words(text: str) -> list[str] | None:
    """Return shell-style tokens of *text*, or None when it cannot be tokenised."""
    try:
        return shlex.split(text)
    except ValueError:
        return None


def _skill_workflow(tokens: list[str]) -> str | None:
    """Return the value of ``--workflow X`` / ``--workflow=X`` in *tokens*."""
    for i, tok in enumerate(tokens):
        if tok == _WORKFLOW_FLAG and i + 1 < len(tokens):
            return tokens[i + 1]
        if tok.startswith(_WORKFLOW_FLAG + "="):
            return tok.split("=", 1)[1] or None
    return None


def _bash_workflow(tokens: list[str]) -> str | None:
    """Return X from ``<path>/workflow run X`` in *tokens*."""
    for i, tok in enumerate(tokens[:-2]):
        if Path(tok).name == "workflow" and tokens[i + 1] == "run":
            target = tokens[i + 2]
            return None if target.startswith("-") else target
    return None


def workflow_name(evt: SessionEvent) -> str | None:
    """Return the workflow label a tool_use names, or None.

    Reads Skill args (``--workflow X``) and Bash commands
    (``./bin/workflow run X``); the label is ``Path(X).stem``.
    """
    inp = evt.tool_input or {}
    if evt.tool_name == "Skill":
        finder, text = _skill_workflow, inp.get("args")
    elif evt.tool_name == "Bash":
        finder, text = _bash_workflow, inp.get("command")
    else:
        return None
    if not isinstance(text, str):
        return None
    tokens = _split_words(text)
    target = finder(tokens) if tokens else None
    return Path(target).stem if target else None


def repo_key(project_path: str) -> str:
    """Fold a worktree project path into its parent repo path."""
    return project_path.split(_WORKTREE_MARKER, 1)[0]


def _window_tools(session: BilledSession, since: datetime) -> list[SessionEvent]:
    """Billed tool_use events of *session* with timestamp >= since."""
    return [e for e in session.billed_events if e.event_type == "tool_use" and e.timestamp >= since]


def _keys_by_tool(session: BilledSession, since: datetime) -> _KeyedEvents:
    return [(e.tool_name or MISSING_KEY, e) for e in _window_tools(session, since)]


def _keys_by_repo(session: BilledSession, since: datetime) -> _KeyedEvents:
    key = repo_key(session.project_path) or MISSING_KEY
    return [(key, e) for e in _window_tools(session, since)]


def _keys_by_workflow(session: BilledSession, since: datetime) -> _KeyedEvents:
    """Attribute each tool_use to the latest workflow named at or before it."""
    active = MISSING_KEY
    labels: dict[int, str] = {}
    for e in session.events:
        active = workflow_name(e) or active
        labels[id(e)] = active
    return [(labels.get(id(e), MISSING_KEY), e) for e in _window_tools(session, since)]


_BLAME_KEYERS: dict[str, Callable[[BilledSession, datetime], _KeyedEvents]] = {
    "tool": _keys_by_tool,
    "repo": _keys_by_repo,
    "workflow": _keys_by_workflow,
}


# ----------------------------------------------------------------------
# Annotation and rows
# ----------------------------------------------------------------------


def annotate_sessions(sessions: list[BilledSession], rules: dict[str, Any]) -> None:
    """Classify and blame each session's full event list in place."""
    classifier = ClassifyEngine(rules)
    blamer = BlameEngine(rules)
    for session in sessions:
        classifier.classify(session.events)
        blamer.attribute(session.events)


def _blame_row(key: str, events: list[SessionEvent]) -> BlameRow:
    stats = list(build_tool_stats(events).values())
    return BlameRow(
        key=key,
        calls=sum(s.count for s in stats),
        cost=sum(s.cost for s in stats),
        avoidable_calls=sum(s.avoidable_count for s in stats),
        review_calls=sum(s.review_count for s in stats),
        avoidable_cost=sum(s.avoidable_cost for s in stats),
        review_cost=sum(s.review_cost for s in stats),
    )


def blame_rows(
    sessions: list[BilledSession], rules: dict[str, Any], by: str, since: datetime
) -> list[BlameRow]:
    """Group billed tool calls since *since* by *by*; sorted by cost descending."""
    keyer = _BLAME_KEYERS.get(by)
    if keyer is None:
        raise ValueError(f"unknown blame dimension: {by!r}")
    annotate_sessions(sessions, rules)
    groups: dict[str, list[SessionEvent]] = {}
    for session in sessions:
        for key, evt in keyer(session, since):
            groups.setdefault(key, []).append(evt)
    rows = [_blame_row(key, events) for key, events in groups.items()]
    rows.sort(key=lambda r: (-r.cost, r.key))
    return rows


def tip_rows(
    sessions: list[BilledSession], rules: dict[str, Any], since: datetime, limit: int
) -> list[TipRow]:
    """Return up to *limit* waste tips from billed events since *since*."""
    annotate_sessions(sessions, rules)
    window = [e for s in sessions for e in s.billed_events if e.timestamp >= since]
    tips = TipsEngine(rules).generate(window, max_tips=limit)
    return [
        TipRow(
            severity=t.severity,
            waste_reason=t.waste_reason,
            count=t.count,
            cost_impact=t.cost_impact,
            level=t.blame_target.level,
            name=t.blame_target.name,
            message=t.message,
            fix_hint=t.fix_hint,
        )
        for t in tips
    ]


def _compare_row(key: str, events: list[SessionEvent]) -> CompareRow:
    return CompareRow(
        key=key,
        calls=len(events),
        input_tokens=sum(e.input_tokens or 0 for e in events),
        output_tokens=sum(e.output_tokens or 0 for e in events),
        cache_read_tokens=sum(e.cache_read_tokens or 0 for e in events),
        cache_creation_tokens=sum(e.cache_creation_tokens or 0 for e in events),
        cost=sum(e.cost_usd or 0.0 for e in events),
    )


def _delta_row(current: CompareRow, previous: CompareRow) -> CompareRow:
    return CompareRow(
        key="delta",
        calls=current.calls - previous.calls,
        input_tokens=current.input_tokens - previous.input_tokens,
        output_tokens=current.output_tokens - previous.output_tokens,
        cache_read_tokens=current.cache_read_tokens - previous.cache_read_tokens,
        cache_creation_tokens=current.cache_creation_tokens - previous.cache_creation_tokens,
        cost=current.cost - previous.cost,
    )


def _compare_by_period(
    api_events: list[SessionEvent], now: datetime, days: int
) -> list[CompareRow]:
    window = timedelta(days=days)
    current = [e for e in api_events if e.timestamp >= now - window]
    previous = [e for e in api_events if now - 2 * window <= e.timestamp < now - window]
    cur_row = _compare_row("current", current)
    prev_row = _compare_row("previous", previous)
    return [prev_row, cur_row, _delta_row(cur_row, prev_row)]


def _compare_by_model(api_events: list[SessionEvent], now: datetime, days: int) -> list[CompareRow]:
    since = now - timedelta(days=days)
    groups: dict[str, list[SessionEvent]] = {}
    for e in api_events:
        if e.timestamp >= since:
            groups.setdefault(e.model or MISSING_KEY, []).append(e)
    rows = [_compare_row(key, events) for key, events in groups.items()]
    rows.sort(key=lambda r: (-r.cost, r.key))
    return rows


_COMPARERS: dict[str, Callable[[list[SessionEvent], datetime, int], list[CompareRow]]] = {
    "period": _compare_by_period,
    "model": _compare_by_model,
}


def compare_rows(
    sessions: list[BilledSession], by: str, now: datetime, days: int
) -> list[CompareRow]:
    """Compare billed api_request usage by period (previous/current/delta) or model."""
    comparer = _COMPARERS.get(by)
    if comparer is None:
        raise ValueError(f"unknown compare dimension: {by!r}")
    api_events = [e for s in sessions for e in s.billed_events if e.event_type == "api_request"]
    return comparer(api_events, now, days)
