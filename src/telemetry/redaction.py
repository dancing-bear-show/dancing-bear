"""Redact fill-drafter Write values before transcripts reach events or the index.

The forms fill file holds filled form values. A fill-drafter Write call carries
those values in its tool input, which the transcript parser and the transcript
index would otherwise copy (events, input previews). This module replaces the
content of such calls with a marker, keeping the tool name, the path and a byte
count. Other tools and other agents are untouched.

Scope: only data derived from a transcript is redacted. The raw Claude Code
transcript file is not modified here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REDACTED_AGENT_TYPES = frozenset({"fill-drafter"})
REDACTED_TOOLS = frozenset({"Write"})
CONTENT_KEY = "content"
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


def redact_tool_input(name: str, raw_input: object, agent_type: str) -> Any:
    """Return raw_input, or a redacted copy for a fill-drafter Write call.

    A malformed (non-dict) input from a redacted call is replaced entirely, so
    nothing can leak through an unexpected shape.
    """
    if name not in REDACTED_TOOLS or agent_type not in REDACTED_AGENT_TYPES:
        return raw_input
    if not isinstance(raw_input, dict):
        return {CONTENT_KEY: "[redacted: fill-drafter Write]"}
    file_path = raw_input.get("file_path")
    redacted: dict[str, object] = {}
    if isinstance(file_path, str):
        redacted["file_path"] = file_path
    redacted[CONTENT_KEY] = (
        f"[redacted: fill-drafter Write, {_byte_count(raw_input.get(CONTENT_KEY))} bytes]"
    )
    return redacted
