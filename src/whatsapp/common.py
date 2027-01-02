"""Small helpers shared by the WhatsApp chat modules (threads, attachments, summarize)."""

from __future__ import annotations

from whatsapp.search import datetime_from_apple
from whatsapp.timewindow import ISO_FMT

SENDER_ME = "me"
SENDER_THEM = "them"


def utc_iso(apple_ts: float | None) -> str:
    """UTC ISO string for an Apple-epoch value; empty when the value is missing."""
    if apple_ts is None:
        return ""
    return datetime_from_apple(float(apple_ts)).strftime(ISO_FMT)
