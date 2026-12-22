"""Shared GmailAuth stub for the gmail pipeline coverage-gap test modules."""

from __future__ import annotations

from calendars.pipeline_base import GmailAuth

__all__ = ["_AUTH"]


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_AUTH = GmailAuth(None, None, None, None)
