"""Request types and runners for the read-only blame, tips and compare commands.

Rich-free by design: output goes through ``core.cli_output.emit_rows``.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.cli_errors import CLIError, ExitCode
from core.cli_output import emit_rows
from core.date_utils import now_utc
from telemetry.insights import (
    BlameRow,
    CompareRow,
    TipRow,
    blame_rows,
    compare_rows,
    tip_rows,
)

if TYPE_CHECKING:
    from telemetry.providers.transcript import TranscriptProvider


@dataclass(frozen=True)
class BlameRequest:
    """Parameters for the blame command."""

    days: int
    by: str
    rules_path: str | None
    projects_dir: str | None


@dataclass(frozen=True)
class TipsRequest:
    """Parameters for the tips command."""

    days: int
    limit: int
    rules_path: str | None
    projects_dir: str | None


@dataclass(frozen=True)
class CompareRequest:
    """Parameters for the compare command."""

    days: int
    by: str
    projects_dir: str | None


def _require_positive(name: str, value: int) -> None:
    if value <= 0:
        raise CLIError(f"--{name} must be > 0 (got {value})")


def _load_rules_checked(rules_path: str | None) -> dict[str, Any]:
    """Load rules; an explicit path that does not exist is an error."""
    from telemetry.rules import load_rules

    if rules_path is None:
        return load_rules(None)
    path = Path(rules_path).expanduser()
    if not path.is_file():
        raise CLIError(f"rules file not found: {rules_path}", ExitCode.NOT_FOUND)
    return load_rules(path)


def _provider(projects_dir: str | None) -> TranscriptProvider:
    from telemetry.providers.transcript import TranscriptProvider

    return TranscriptProvider(
        projects_dir=Path(projects_dir).expanduser() if projects_dir else None,
    )


def _headers(row_type: type) -> list[str]:
    return [f.name for f in fields(row_type)]


def run_blame(request: BlameRequest, fmt: str) -> int:
    """Attribute tool calls and cost to a dimension."""
    _require_positive("days", request.days)
    rules = _load_rules_checked(request.rules_path)
    since = now_utc() - timedelta(days=request.days)
    sessions = _provider(request.projects_dir).get_billed_sessions(since=since)
    rows = blame_rows(sessions, rules, request.by, since)
    return emit_rows(
        rows,
        fmt,
        headers=_headers(BlameRow),
        empty_msg="No tool calls found.",
        structured_empty=True,
    )


def run_tips(request: TipsRequest, fmt: str) -> int:
    """Emit ranked waste-reduction tips."""
    _require_positive("days", request.days)
    _require_positive("limit", request.limit)
    rules = _load_rules_checked(request.rules_path)
    since = now_utc() - timedelta(days=request.days)
    sessions = _provider(request.projects_dir).get_billed_sessions(since=since)
    rows = tip_rows(sessions, rules, since, request.limit)
    return emit_rows(
        rows,
        fmt,
        headers=_headers(TipRow),
        empty_msg="No tips found.",
        structured_empty=True,
    )


def run_compare(request: CompareRequest, fmt: str) -> int:
    """Compare usage across periods or models."""
    _require_positive("days", request.days)
    now = now_utc()
    span = 2 * request.days if request.by == "period" else request.days
    since = now - timedelta(days=span)
    sessions = _provider(request.projects_dir).get_billed_sessions(since=since)
    rows = compare_rows(sessions, request.by, now, request.days)
    return emit_rows(
        rows,
        fmt,
        headers=_headers(CompareRow),
        empty_msg="No usage found.",
        structured_empty=True,
    )
