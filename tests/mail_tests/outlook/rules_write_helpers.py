"""Shared helpers for the split test_outlook_processors_rules_write test modules."""

from __future__ import annotations

from unittest.mock import MagicMock

from mail.outlook.processors_rules_helpers import RuleContext

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_client(**kwargs) -> MagicMock:
    """Return a MagicMock client pre-configured with sensible defaults."""
    client = MagicMock()
    client.list_filters.return_value = kwargs.pop("list_filters", [])
    client.get_label_id_map.return_value = kwargs.pop("name_to_id", {})
    client.get_folder_path_map.return_value = kwargs.pop("folder_path_map", {})
    client.get_folder_id_map.return_value = kwargs.pop("folder_id_map", {})
    for k, v in kwargs.items():
        setattr(client, k, v)
    return client


def _make_ctx(**kwargs) -> RuleContext:
    """Build a minimal RuleContext for unit tests of private helpers."""
    client = kwargs.pop("client", MagicMock())
    return RuleContext(
        client=client,
        name_to_id=kwargs.pop("name_to_id", {}),
        folder_map=kwargs.pop("folder_map", {}),
        move_to_folders=kwargs.pop("move_to_folders", False),
    )
