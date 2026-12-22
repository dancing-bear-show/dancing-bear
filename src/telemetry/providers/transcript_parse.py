"""JSONL record parsing helpers for TranscriptProvider.

Standalone functions that parse raw JSONL records from Claude Code transcript
files into SessionEvent and AgentSummary model objects.  TranscriptProvider
delegates to these helpers so the per-record parse logic can be read, tested,
and reasoned about independently of session discovery and aggregation.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

from core.date_utils import now_utc, parse_iso_utc
from telemetry.models import AgentSummary, SessionEvent
from telemetry.redaction import agent_type_for_transcript, redact_tool_input

logger = logging.getLogger(__name__)

JSONL_GLOB = "*.jsonl"
SUBDIR_GLOB = "*/subagents/*.jsonl"

# Model name Claude Code records for its own non-billable calls (e.g. context
# compaction summaries).
SYNTHETIC_MODEL = "<synthetic>"

MessageKey = tuple[str, str | None]


class CostFn(Protocol):
    """Prices one call: (model, input, output, cache_read, cache_create[, cache_1h])."""

    def __call__(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_read: int,
        cache_create: int,
        cache_1h: int = 0,
    ) -> float: ...


def message_key(message_id: str | None, request_id: str | None) -> MessageKey | None:
    """Return the dedup key for a billed call, or None when it cannot be identified.

    Records without a ``message.id`` (older transcript formats) cannot be matched
    to their duplicates, so they are always treated as unique.
    """
    if not message_id:
        return None
    return (message_id, request_id)


def int_or_zero(value: object) -> int:
    """Return *value* as an int token count; 0 for null, bool, or non-numeric."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def extract_cache_creation(usage: dict) -> tuple[int, int]:
    """Return ``(total, one_hour)`` cache-creation tokens from a usage block.

    Three transcript schema variants carry the total, tried in order so tokens
    are never summed from more than one:

    1. ``cache_creation_input_tokens`` is a number. The 5m/1h split, if any,
       lives under the separate ``cache_creation`` dict.
    2. ``cache_creation_input_tokens`` is itself a dict of
       ``ephemeral_5m_input_tokens`` / ``ephemeral_1h_input_tokens``.
    3. Older transcripts carry the two tiers as literal dotted top-level keys
       (``"cache_creation.ephemeral_5m_input_tokens"``).

    ``one_hour`` is 0 when no tier split is present, so the whole total is then
    priced at the 5-minute rate.
    """
    cc = usage.get("cache_creation_input_tokens")
    if isinstance(cc, dict):
        cache_5m = int_or_zero(cc.get("ephemeral_5m_input_tokens"))
        cache_1h = int_or_zero(cc.get("ephemeral_1h_input_tokens"))
        return cache_5m + cache_1h, cache_1h
    if cc is None and (
        "cache_creation.ephemeral_5m_input_tokens" in usage
        or "cache_creation.ephemeral_1h_input_tokens" in usage
    ):
        cache_5m = int_or_zero(usage.get("cache_creation.ephemeral_5m_input_tokens"))
        cache_1h = int_or_zero(usage.get("cache_creation.ephemeral_1h_input_tokens"))
        return cache_5m + cache_1h, cache_1h
    total = int_or_zero(cc)
    detail = usage.get("cache_creation")
    cache_1h = (
        int_or_zero(detail.get("ephemeral_1h_input_tokens")) if isinstance(detail, dict) else 0
    )
    return total, cache_1h


def is_billable_usage(model: str, usage: dict, cache_create: int) -> bool:
    """Return True when a usage block is a real, non-empty billed call.

    ``<synthetic>`` records and records whose token counts are all zero are
    neither priced nor counted as calls.
    """
    if not usage or model == SYNTHETIC_MODEL:
        return False
    return (
        any(
            int_or_zero(usage.get(k))
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens")
        )
        or cache_create > 0
    )


def collapse_streamed_snapshots(events: list[SessionEvent]) -> list[SessionEvent]:
    """Keep one ``api_request`` event per billed call within one transcript file.

    An assistant turn is written as one record per content block (thinking,
    text, each tool_use), each repeating the call's usage. ``input_tokens`` and
    the cache counts are final on every copy, but ``output_tokens`` is a
    mid-stream snapshot that only the last copy completes, so the copy with the
    largest ``output_tokens`` (the first, on a tie) is kept and the others are
    dropped. Events without a message id, and all non-``api_request`` events,
    pass through in order.
    """
    best: dict[MessageKey, SessionEvent] = {}
    for e in events:
        key = message_key(e.message_id, e.request_id) if e.event_type == "api_request" else None
        if key is None:
            continue
        prev = best.get(key)
        if prev is None or (e.output_tokens or 0) > (prev.output_tokens or 0):
            best[key] = e
    kept = {id(e) for e in best.values()}
    return [
        e
        for e in events
        if e.event_type != "api_request"
        or message_key(e.message_id, e.request_id) is None
        or id(e) in kept
    ]


def parse_assistant_record(
    record: dict,
    agent_tool_inputs: dict[str, dict],
    sequence: int,
    compute_cost_fn: CostFn,
    agent_type: str = "",
) -> tuple[list[SessionEvent], int]:
    """Parse one assistant JSONL record into SessionEvent objects.

    Returns (new_events, updated_sequence).

    Args:
        record: Raw decoded JSONL record dict.
        agent_tool_inputs: Mutable map of tool_use_id -> Agent tool input,
            updated in-place when an Agent tool_use block is encountered.
        sequence: Current sequence counter; incremented for each new event.
        compute_cost_fn: ``CostFn`` pricing one call in USD.
        agent_type: Agent type of the transcript's subagent, "" for the main
            session; every fill-drafter tool input is redacted to its path fields.
    """
    new_events: list[SessionEvent] = []
    session_id = record.get("sessionId", "")
    ts = parse_iso_utc(record.get("timestamp", "")) or now_utc()
    msg = record.get("message") or {}
    # `or {}`: a JSON null value defeats the .get default.
    usage = msg.get("usage") or {}
    model = msg.get("model") or ""
    content = msg.get("content") or []

    input_tokens = int_or_zero(usage.get("input_tokens"))
    output_tokens = int_or_zero(usage.get("output_tokens"))
    cache_read = int_or_zero(usage.get("cache_read_input_tokens"))
    cache_create, cache_1h = extract_cache_creation(usage)

    cost = 0.0
    billable = is_billable_usage(model, usage, cache_create)
    if billable:
        cost = compute_cost_fn(
            model, input_tokens, output_tokens, cache_read, cache_create, cache_1h
        )
        sequence += 1
        new_events.append(
            SessionEvent(
                timestamp=ts,
                event_type="api_request",
                sequence=sequence,
                session_id=session_id,
                model=model,
                cost_usd=cost,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read,
                cache_creation_tokens=cache_create,
                cache_creation_1h_tokens=cache_1h,
                message_id=msg.get("id"),
                request_id=record.get("requestId"),
            )
        )

    tool_blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
    per_tool_cost = cost / len(tool_blocks) if billable and tool_blocks else 0.0

    for block in tool_blocks:
        tool_name = block.get("name", "")
        tool_id = block.get("id", "")
        tool_input = redact_tool_input(tool_name, block.get("input", {}), agent_type)
        if tool_name == "Agent":
            agent_tool_inputs[tool_id] = tool_input
        sequence += 1
        new_events.append(
            SessionEvent(
                timestamp=ts,
                event_type="tool_use",
                sequence=sequence,
                session_id=session_id,
                tool_name=tool_name,
                tool_input=tool_input,
                model=model,
                cost_usd=per_tool_cost,
                cost_is_estimated=True,
                message_id=msg.get("id"),
                request_id=record.get("requestId"),
                tool_use_id=tool_id or None,
            )
        )

    return new_events, sequence


def parse_user_record(
    record: dict,
    agent_tool_inputs: dict[str, dict],
    compute_cost_fn: CostFn,
) -> AgentSummary | None:
    """Parse one user JSONL record into an AgentSummary, or None if not an agent result.

    Args:
        record: Raw decoded JSONL record dict.
        agent_tool_inputs: Map of tool_use_id -> Agent tool input built from
            preceding assistant records.
        compute_cost_fn: ``CostFn`` pricing one call in USD.
    """
    tool_use_result = record.get("toolUseResult")
    if not tool_use_result or "agentId" not in tool_use_result:
        return None

    agent_id = tool_use_result["agentId"]
    agent_type = tool_use_result.get("agentType", "")
    total_tokens = tool_use_result.get("totalTokens", 0)
    total_tool_uses = tool_use_result.get("totalToolUseCount", 0)
    duration_ms = tool_use_result.get("totalDurationMs", 0)
    # `or {}`: a JSON null value defeats the .get default.
    sub_usage = tool_use_result.get("usage") or {}

    sub_input = int_or_zero(sub_usage.get("input_tokens"))
    sub_output = int_or_zero(sub_usage.get("output_tokens"))
    sub_cache_read = int_or_zero(sub_usage.get("cache_read_input_tokens"))
    sub_cache_create, sub_cache_1h = extract_cache_creation(sub_usage)

    content_blocks = record.get("message", {}).get("content", [])
    tool_use_id = next(
        (b.get("tool_use_id") for b in content_blocks if b.get("type") == "tool_result"),
        None,
    )
    agent_input = agent_tool_inputs.get(tool_use_id or "", {})
    description = agent_input.get("description", "")
    agent_model = agent_input.get("model", "")

    cost = compute_cost_fn(
        agent_model, sub_input, sub_output, sub_cache_read, sub_cache_create, sub_cache_1h
    )
    return AgentSummary(
        agent_id=agent_id,
        agent_type=agent_type,
        description=description,
        model=agent_model,
        duration_ms=duration_ms,
        total_tokens=total_tokens,
        total_tool_uses=total_tool_uses,
        cost_usd=cost,
    )


def parse_session_file(
    path: Path,
    compute_cost_fn: CostFn,
) -> tuple[list[SessionEvent], list[AgentSummary]]:
    """Parse a JSONL transcript file and return (events, agents).

    For each billed assistant call, one ``api_request`` SessionEvent is emitted
    (the per-content-block copies of one call are collapsed by
    ``collapse_streamed_snapshots``).  For each tool_use block inside that assistant message, one
    ``tool_use`` SessionEvent is emitted.  If a user message carries a
    ``toolUseResult`` with an ``agentId``, an AgentSummary is created.

    Args:
        path: Path to a ``.jsonl`` transcript file.
        compute_cost_fn: ``CostFn`` pricing one call in USD.
    """
    events: list[SessionEvent] = []
    agents: list[AgentSummary] = []
    agent_tool_inputs: dict[str, dict] = {}
    agent_type = agent_type_for_transcript(path)
    sequence = 0

    with open(path, encoding="utf-8") as fh:
        for raw_line in fh:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                record = json.loads(raw_line)
            except json.JSONDecodeError:
                continue

            msg_type = record.get("type")
            if msg_type == "assistant":
                new_evts, sequence = parse_assistant_record(
                    record, agent_tool_inputs, sequence, compute_cost_fn, agent_type
                )
                events.extend(new_evts)
            elif msg_type == "user":
                agent = parse_user_record(record, agent_tool_inputs, compute_cost_fn)
                if agent is not None:
                    agents.append(agent)

    return collapse_streamed_snapshots(events), agents


def iter_jsonl_files(project_dir: Path) -> Iterator[tuple[Path, str]]:
    """Yield (jsonl_path, session_id) for all JSONL files under project_dir.

    Handles two storage layouts:
    - New (post-Apr 2026): ``<project>/<session-uuid>.jsonl``
      session_id = file stem
    - Old (pre-Apr 2026): ``<project>/<session-uuid>/subagents/<agent-id>.jsonl``
      session_id = the ``<session-uuid>`` directory name
    """
    for jsonl_file in project_dir.glob(JSONL_GLOB):
        yield jsonl_file, jsonl_file.stem
    for jsonl_file in project_dir.glob(SUBDIR_GLOB):
        # path is <project>/<session-uuid>/subagents/<agent-id>.jsonl
        # parent is <project>/<session-uuid>/subagents
        # parent.parent is <project>/<session-uuid>
        yield jsonl_file, jsonl_file.parent.parent.name
