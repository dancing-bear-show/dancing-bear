"""Cross-session billing: which parsed events count toward cost, and windowed totals.

A resumed or compacted session copies earlier records into a new file, so the same
billed call can appear in several sessions or files. These helpers bill each call once.
"""

from dataclasses import dataclass
from datetime import datetime

from telemetry.models import AgentSummary, SessionEvent
from telemetry.providers.transcript_parse import MessageKey, message_key


@dataclass
class SessionUnit:
    """One parsed session (a flat file, or an old-format subagent file group)."""

    session_id: str
    project_path: str
    events: list[SessionEvent]
    agents: list[AgentSummary]
    fallback_ts: datetime  # file mtime; used when the session has no events

    @property
    def start_time(self) -> datetime:
        return min((e.timestamp for e in self.events), default=self.fallback_ts)

    @property
    def api_events(self) -> list[SessionEvent]:
        return [e for e in self.events if e.event_type == "api_request"]


@dataclass
class BilledSession:
    """One parsed session plus the subset of its events that count toward cost.

    ``events`` is the full parsed list; ``billed_events`` holds the same event
    objects that are billed (api_request calls and their tool_use events).
    """

    session_id: str
    project_path: str
    events: list[SessionEvent]
    billed_events: list[SessionEvent]


@dataclass
class SnapshotSeen:
    """The largest output count and cost already counted for one billed call."""

    output_tokens: int
    cost: float


def unbilled_part(
    e: SessionEvent, seen: dict[MessageKey, SnapshotSeen] | None
) -> tuple[float, int, bool] | None:
    """Return ``(cost, output_tokens, first_copy)`` not yet counted for *e*, or None.

    A call repeated in another file (a resumed session) contributes only its
    output growth over what *seen* already holds; input and cache tokens are
    final on the first copy and are not added again (``first_copy`` False).
    None means the copy adds nothing. Updates *seen*.
    """
    cost = e.cost_usd or 0.0
    output = e.output_tokens or 0
    key = message_key(e.message_id, e.request_id)
    if seen is None or key is None:
        return cost, output, True
    prev = seen.get(key)
    if prev is not None and output <= prev.output_tokens:
        return None
    seen[key] = SnapshotSeen(output, cost)
    if prev is None:
        return cost, output, True
    return cost - prev.cost, output - prev.output_tokens, False


def global_max_output(units: list[SessionUnit]) -> dict[MessageKey, int]:
    """Return the largest ``output_tokens`` per billed call across *units*."""
    global_max: dict[MessageKey, int] = {}
    for unit in units:
        for e in unit.api_events:
            key = message_key(e.message_id, e.request_id)
            if key is not None:
                global_max[key] = max(global_max.get(key, -1), e.output_tokens or 0)
    return global_max


def billable_events(
    api_events: list[SessionEvent],
    billed: set[MessageKey],
    global_max: dict[MessageKey, int],
) -> list[SessionEvent]:
    """Return the events of one session that are billed to it; update *billed*.

    A resumed or compacted session copies earlier records into a new file, so
    one call can appear in several sessions, sometimes as an incomplete
    snapshot. The call is billed once: to the first session (in scan order)
    holding its completed snapshot (``global_max``). Copies in other sessions,
    and incomplete copies anywhere, are dropped. Events without a message id
    are always billed.
    """
    kept: list[SessionEvent] = []
    for e in api_events:
        key = message_key(e.message_id, e.request_id)
        if key is None:
            kept.append(e)
        elif key not in billed and (e.output_tokens or 0) == global_max.get(key):
            billed.add(key)
            kept.append(e)
    return kept


def attribute_tool_costs(
    events: list[SessionEvent], billed: list[SessionEvent]
) -> list[SessionEvent]:
    """Return the billed tool_use events, with each call's cost split among them.

    One tool_use is kept per ``(message_id, request_id, tool_use_id)`` whose
    call is in *billed*; the call's cost is split evenly across its distinct
    tool_use ids and written to ``cost_usd``. A tool_use without a message
    key cannot be matched to a call: it is kept as is, not deduplicated.
    A tool_use without an id has nothing to deduplicate on, so each one is
    kept and counted in the split.
    """
    call_cost = {
        key: e.cost_usd or 0.0
        for e in billed
        if (key := message_key(e.message_id, e.request_id)) is not None
    }
    kept: list[SessionEvent] = []
    per_call: dict[MessageKey, list[SessionEvent]] = {}
    seen: set[tuple[MessageKey, str]] = set()
    for e in events:
        if e.event_type != "tool_use":
            continue
        key = message_key(e.message_id, e.request_id)
        if key is None:
            kept.append(e)
        elif key in call_cost and (e.tool_use_id is None or (key, e.tool_use_id) not in seen):
            if e.tool_use_id is not None:
                seen.add((key, e.tool_use_id))
            per_call.setdefault(key, []).append(e)
            kept.append(e)
    for key, tools in per_call.items():
        share = call_cost[key] / len(tools)
        for e in tools:
            e.cost_usd = share
    return kept


def accumulate_windowed_event(
    e: SessionEvent,
    bucket_start: datetime,
    num_slots: int,
    totals: dict,
    seen: dict[MessageKey, SnapshotSeen] | None = None,
) -> None:
    """Add one api_request event's cost and tokens into the running totals dict.

    ``seen`` tracks billed calls across every file in the scan; see
    ``unbilled_part``.
    """
    part = unbilled_part(e, seen)
    if part is None:
        return
    cost, output, first_copy = part
    totals["cost"] += cost
    totals["output_tokens"] += output
    if first_copy:
        totals["input_tokens"] += e.input_tokens or 0
        totals["cache_read_tokens"] += e.cache_read_tokens or 0
    if e.model:
        totals["models"][e.model] = totals["models"].get(e.model, 0.0) + cost
    offset = (e.timestamp - bucket_start).total_seconds()
    if 0.0 <= offset < num_slots * 3600:
        totals["hourly_costs"][min(int(offset / 3600), num_slots - 1)] += cost
