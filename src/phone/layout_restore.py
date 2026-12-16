"""Faithful export -> plan conversion (restore the current layout as-is)."""

from __future__ import annotations

import sys
from typing import Any

from .layout_merge import MergePlan


def _unique_name(name: str, taken: set[str]) -> str:
    """Return name, or 'name (2)', 'name (3)'... when already taken."""
    if name not in taken:
        return name
    n = 2
    while f"{name} ({n})" in taken:
        n += 1
    return f"{name} ({n})"


def restore_plan(layout: dict[str, Any]) -> MergePlan:
    """Convert a layout export into a plan that reproduces it exactly.

    Dock, page-1 pins, per-page loose apps, folder names/contents and folder
    order are preserved. Duplicate folder names get a ' (N)' suffix because plan
    folders are keyed by name.
    """
    dock = [b for b in (layout.get("dock") or []) if b]
    plan = MergePlan(dock=dock)
    for idx, page in enumerate(layout.get("pages") or [], start=1):
        apps = [b for b in (page.get("apps") or []) if b]
        names: list[str] = []
        for folder in page.get("folders") or []:
            original = folder.get("name") or "Folder"
            name = _unique_name(original, set(plan.folders))
            if name != original:
                print(
                    f"Warning: duplicate folder {original!r} on page {idx} renamed to {name!r}",
                    file=sys.stderr,
                )
            plan.folders[name] = [b for b in (folder.get("apps") or []) if b]
            names.append(name)
        plan.pages[idx] = {"apps": apps, "folders": names}
    if 1 in plan.pages:
        plan.pins = list(plan.pages[1]["apps"])
    return plan
