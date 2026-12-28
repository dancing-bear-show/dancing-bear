"""Redact fill-drafter tool inputs before transcripts reach events or the index.

The forms fill file holds filled form values. A fill-drafter tool call can carry
those values in its input (Write content, a Grep pattern), which the transcript
parser and the transcript index would otherwise copy (events, input previews).
For a fill-drafter, every tool input is reduced to an allowlist of path fields;
all other fields are replaced with a marker (and a byte count for strings). Other
agents are untouched.

Scope: only data derived from a transcript is redacted. The raw Claude Code
transcript file is not modified here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REDACTED_AGENT_TYPES = frozenset({"fill-drafter"})
SAFE_INPUT_KEYS = frozenset({"file_path", "path", "glob"})
INPUT_KEY = "input"
META_SUFFIX = ".meta.json"


def agent_type_for_transcript(path: Path) -> str:
    """Return the agentType from the sibling ``<stem>.meta.json``, or "" if unknown."""
    meta = path.with_name(path.stem + META_SUFFIX)
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    value = data.get("agentType") if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


def _byte_count(value: object) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8", errors="replace"))
    return 0


def _marker(name: str, value: object) -> str:
    if isinstance(value, str):
        return f"[redacted: fill-drafter {name}, {_byte_count(value)} bytes]"
    return f"[redacted: fill-drafter {name}]"


def redact_tool_input(name: str, raw_input: object, agent_type: str) -> Any:
    """Return raw_input, or an allowlisted copy for any fill-drafter tool call.

    Fails closed: only string values under SAFE_INPUT_KEYS survive, so a tool
    added to the agent later is covered. A malformed (non-dict) input is
    replaced entirely, so nothing can leak through an unexpected shape.
    """
    if agent_type not in REDACTED_AGENT_TYPES:
        return raw_input
    if not isinstance(raw_input, dict):
        return {INPUT_KEY: _marker(name, None)}
    redacted: dict[str, object] = {}
    for key, value in raw_input.items():
        if key in SAFE_INPUT_KEYS and isinstance(value, str):
            redacted[key] = value
        else:
            redacted[str(key)] = _marker(name, value)
    return redacted
