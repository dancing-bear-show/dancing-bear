"""Shared helpers for the split test_outlook_rules_reconcile test modules."""

from __future__ import annotations

from unittest.mock import MagicMock

from mail.outlook.consumers import OutlookRulesPlanPayload, OutlookRulesSyncPayload

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_client(**kwargs) -> MagicMock:
    """Return a MagicMock client pre-configured with sensible defaults."""
    client = MagicMock()
    client.list_filters.return_value = kwargs.pop("list_filters", [])
    client.get_label_id_map.return_value = kwargs.pop("name_to_id", {})
    client.get_folder_path_map.return_value = kwargs.pop("folder_path_map", {})
    for k, v in kwargs.items():
        setattr(client, k, v)
    return client


def _sync_payload(
    client: MagicMock,
    *,
    dry_run: bool = False,
    delete_missing: bool = False,
    reconcile: bool = False,
) -> OutlookRulesSyncPayload:
    return OutlookRulesSyncPayload(
        client=client,
        config_path="/test.yaml",
        dry_run=dry_run,
        delete_missing=delete_missing,
        reconcile=reconcile,
    )


# ============================================================
# NEW TESTS ADDED: plan preview + data-loss regression fixes
# ============================================================


def _plan_payload(client, *, reconcile=False):
    return OutlookRulesPlanPayload(
        client=client,
        config_path="/test.yaml",
        reconcile=reconcile,
    )
