"""Shared constants and tool probe for the guard-hook test modules."""

from __future__ import annotations

import shutil

from tests.fixtures import repo_root

__all__ = ["HOOKS_DIR", "_missing_tool"]

HOOKS_DIR = repo_root() / ".claude" / "hooks"


def _missing_tool() -> str | None:
    """Return the name of the first required tool that is not on PATH."""
    for tool in ("bash", "jq"):
        if shutil.which(tool) is None:
            return tool
    return None
