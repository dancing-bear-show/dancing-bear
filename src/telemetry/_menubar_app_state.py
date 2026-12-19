"""Constants, window cycles, and pure helpers for the macOS menubar app.

Module state (``_app_version_cache``) lives here only; callers reach it through
this module so patching stays effective.
"""

import subprocess  # nosec B404 - subprocess imported deliberately; individual call sites carry their own B602/B603 review
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from core.date_utils import now_utc
from telemetry._menubar_display import _window_since_impl
from telemetry.models import SessionSummary

# Shared with the sibling _menubar_app_* mixins, telemetry.menubar and tests.
__all__ = [
    "MenuRefreshData",
    "_OTEL_WINDOWS",
    "_STORAGE_WARN_DAYS",
    "_VERSION",
    "_WINDOWS",
    "_app_version_cache",
    "_build_version",
    "_get_app_version",
    "_month_since",
    "_project_short",
    "_window_since",
]

_STORAGE_WARN_DAYS = 30
_VERSION = "v1.1.0"

# Cycle order: (label, seconds) — None seconds means "since today midnight"
_WINDOWS: list[tuple[str, int | None]] = [
    ("last 1h", 3600),
    ("today", None),
    ("last 7d", 7 * 86400),
    ("last 30d", 30 * 86400),
]

# Cycle order for OTel time windows: (label, window_str) passed to get_display_data()
_OTEL_WINDOWS: list[tuple[str, str]] = [
    ("last 1h", "1h"),
    ("last 24h", "24h"),
    ("last 7d", "7d"),
    ("last 30d", "30d"),
]

_app_version_cache: str | None = None


@dataclass(frozen=True)
class MenuRefreshData:
    """Current-window usage metrics passed to _update_menu."""

    window_totals: dict
    avg_hourly: float
    mtd_cost: float


def _build_version() -> str:
    try:
        sha = subprocess.check_output(  # nosec B603 B607 - fixed git command with no user input
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return f"{_VERSION} ({sha})"
    except (subprocess.CalledProcessError, FileNotFoundError):
        return _VERSION


def _get_app_version() -> str:
    global _app_version_cache  # noqa: PLW0603
    if _app_version_cache is None:
        _app_version_cache = _build_version()
    return _app_version_cache


def _month_since() -> datetime:
    """Return UTC midnight on the 1st of the current calendar month."""
    now = now_utc()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _window_since(seconds: int | None) -> datetime:
    """Return the UTC datetime marking the start of the window."""
    return _window_since_impl(seconds)


def _project_short(s: SessionSummary) -> str:
    if not s.project_path:
        return s.session_id[:8]
    parts = [p for p in s.project_path.split("/") if p]
    return parts[-1][:28] if parts else s.session_id[:8]
