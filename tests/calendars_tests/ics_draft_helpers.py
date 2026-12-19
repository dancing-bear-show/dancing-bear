"""Shared plan-file and fake Gmail client helpers for the ICS draft consumer tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from tests.fixtures import write_yaml

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_plan_yaml(events: list[dict], tmp_dir: str) -> Path:
    """Write a plan YAML file and return its path."""
    written = write_yaml({"events": events}, dir=tmp_dir, filename="plan.yaml")
    return Path(written)


def _fake_gmail_client(draft_id: str = "draft-abc-123") -> MagicMock:
    """Return a mock GmailClient that records calls to create_draft_raw."""
    client = MagicMock()
    client.create_draft_raw.return_value = {"id": draft_id}
    return client
