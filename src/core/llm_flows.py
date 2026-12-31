"""Flow catalog for ``llm flows``: curated ``.llm/FLOWS.yaml`` plus built mail/phone flows.

A flow is a dict with ``id``, ``title``, ``tags`` and ``commands`` (the shape
``mail.agentic.build_flows`` already emits). Curated entries are normalized to
that shape; tags are the section name plus ``curated``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.yamlio import load_config

CURATED_FILENAME = "FLOWS.yaml"
CURATED_TAG = "curated"


def _curated_commands(entry: dict[str, Any]) -> list[str]:
    """Return the command list of a curated entry (``steps`` wins over ``cmd``)."""
    steps = entry.get("steps")
    if steps:
        return [str(s) for s in steps]
    cmd = entry.get("cmd")
    return [str(cmd)] if cmd else []


def load_curated_flows(path: Path) -> list[dict[str, Any]]:
    """Load ``curated:`` sections from ``path`` as normalized flows; [] if absent."""
    sections = (load_config(str(path)).get("curated")) or {}
    flows: list[dict[str, Any]] = []
    for section, entries in sections.items():
        for entry in entries or []:
            flows.append(
                {
                    "id": entry["id"],
                    "title": entry.get("desc", ""),
                    "tags": [str(section), CURATED_TAG],
                    "commands": _curated_commands(entry),
                }
            )
    return flows


def merge_flows(built: list[dict[str, Any]], curated: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return built + curated flows; raise ValueError on a duplicate id."""
    seen: set[str] = set()
    for flow in [*built, *curated]:
        flow_id = str(flow.get("id"))
        if flow_id in seen:
            raise ValueError(f"duplicate flow id: {flow_id}")
        seen.add(flow_id)
    return [*built, *curated]
