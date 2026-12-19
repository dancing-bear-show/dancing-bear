"""Outlook rules write-path tests: sync delete."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from mail.outlook.consumers import OutlookRulesSyncPayload
from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_write_helpers import _make_client

# ---------------------------------------------------------------------------
# OutlookRulesSyncProcessor._delete_one_rule
# ---------------------------------------------------------------------------


class TestDeleteOneRule(unittest.TestCase):
    """Lines 163-169 / branches 163->164, 163->165."""

    def test_dry_run_returns_true_without_calling_delete(self):
        """dry_run=True: returns True, delete_filter never called."""
        mock_client = MagicMock()
        proc = OutlookRulesSyncProcessor()
        result = proc._delete_one_rule(mock_client, "rule-99", dry_run=True)
        self.assertTrue(result)
        mock_client.delete_filter.assert_not_called()

    def test_no_rid_returns_true_without_calling_delete(self):
        """Empty rid: returns True, delete_filter never called."""
        mock_client = MagicMock()
        proc = OutlookRulesSyncProcessor()
        result = proc._delete_one_rule(mock_client, None, dry_run=False)
        self.assertTrue(result)
        mock_client.delete_filter.assert_not_called()

    def test_apply_path_calls_delete_filter(self):
        """dry_run=False and valid rid: delete_filter called, returns True."""
        mock_client = MagicMock()
        mock_client.delete_filter.return_value = None
        proc = OutlookRulesSyncProcessor()
        result = proc._delete_one_rule(mock_client, "rule-42", dry_run=False)
        self.assertTrue(result)
        mock_client.delete_filter.assert_called_once_with("rule-42")

    def test_delete_filter_exception_returns_false(self):
        """delete_filter raising an exception: returns False."""
        mock_client = MagicMock()
        mock_client.delete_filter.side_effect = Exception("Not found")
        proc = OutlookRulesSyncProcessor()
        result = proc._delete_one_rule(mock_client, "bad-rule", dry_run=False)
        self.assertFalse(result)
        mock_client.delete_filter.assert_called_once_with("bad-rule")


# ---------------------------------------------------------------------------
# OutlookRulesSyncProcessor._delete_missing_rules
# ---------------------------------------------------------------------------


class TestDeleteMissingRules(unittest.TestCase):
    """Lines 184-185: the body of _delete_missing_rules."""

    def test_deletes_rules_not_in_desired_set(self):
        """Rules whose keys are not in desired_keys are deleted."""
        mock_client = MagicMock()
        mock_client.delete_filter.return_value = None

        existing = {
            "key-keep": {"id": "r-keep"},
            "key-remove": {"id": "r-remove"},
        }
        desired_keys = {"key-keep"}

        payload = OutlookRulesSyncPayload(client=mock_client, config_path="/t.yaml", dry_run=False)
        proc = OutlookRulesSyncProcessor()
        deleted = proc._delete_missing_rules(existing, desired_keys, payload)

        self.assertEqual(deleted, 1)
        mock_client.delete_filter.assert_called_once_with("r-remove")

    def test_dry_run_counts_without_deleting(self):
        """dry_run=True: counts the rules to delete but never calls delete_filter."""
        mock_client = MagicMock()
        existing = {
            "key-a": {"id": "r-a"},
            "key-b": {"id": "r-b"},
        }
        payload = OutlookRulesSyncPayload(client=mock_client, config_path="/t.yaml", dry_run=True)
        proc = OutlookRulesSyncProcessor()
        deleted = proc._delete_missing_rules(existing, set(), payload)

        self.assertEqual(deleted, 2)
        mock_client.delete_filter.assert_not_called()

    def test_nothing_to_delete_returns_zero(self):
        """When every existing key is desired, nothing is deleted."""
        mock_client = MagicMock()
        existing = {"key-a": {"id": "r-a"}}
        payload = OutlookRulesSyncPayload(client=mock_client, config_path="/t.yaml", dry_run=False)
        proc = OutlookRulesSyncProcessor()
        deleted = proc._delete_missing_rules(existing, {"key-a"}, payload)

        self.assertEqual(deleted, 0)
        mock_client.delete_filter.assert_not_called()


# ---------------------------------------------------------------------------
# Full sync with delete_missing=True
# ---------------------------------------------------------------------------


class TestSyncWithDeleteMissing(unittest.TestCase):
    """Exercise the delete_missing branch in process()."""

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_delete_missing_removes_stale_rules(self, mock_norm, mock_load):
        """delete_missing=True causes stale rules to be removed."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [{"match": {"from": "keep@example.com"}, "action": {}}]

        # Stale rule has no corresponding desired spec
        stale_rule = {
            "id": "stale-99",
            "criteria": {"from": "stale@example.com"},
            "action": {},
        }
        mock_client = _make_client(list_filters=[stale_rule])
        mock_client.delete_filter.return_value = None

        payload = OutlookRulesSyncPayload(
            client=mock_client,
            config_path="/t.yaml",
            dry_run=False,
            delete_missing=True,
        )
        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.deleted, 1)
        mock_client.delete_filter.assert_called_once_with("stale-99")


if __name__ == "__main__":
    unittest.main()
