"""Shared types for the offline memory check catalog."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from memory.models import MemoryStore


@dataclass(frozen=True)
class CheckResult:
    """One finding from the offline check catalog.

    severity is one of 'error' | 'warn' | 'info'; check_id is the stable
    catalog id used by `validate --check <id>`; target is the memory slug
    or MEMORY.md path the finding attaches to; fixable indicates whether
    --fix can repair it; detail carries optional side-by-side excerpts
    (used by contradiction-topic-overlap).
    """

    check_id: str
    severity: str
    target: str
    message: str
    fixable: bool
    detail: str | None = None


@dataclass(frozen=True)
class _CheckContext:
    """Per-run parameters shared across all dispatched checks."""

    repo: Path | None
    claude_md_paths: tuple[Path, ...]
    fix: bool


Check = Callable[[MemoryStore, "_CheckContext"], tuple[CheckResult, ...]]
