"""Outlook rules reconcile tests: case churn."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_reconcile_helpers import (
    _make_client,
    _sync_payload,
)

# ---------------------------------------------------------------------------
# Defect C: identical action differing only in case must not churn
# ---------------------------------------------------------------------------


class TestReconcileCaseChurn(unittest.TestCase):
    """A live rule whose action already matches must not be churned on every run.

    Regression guard: live rules store criteria in UPPERCASE (e.g. NINTENDO.NET),
    the derive step emits lowercase (nintendo.net).  Before this fix, the full
    rule key (_create_rule_key) preserved raw case, so a live rule differing only
    in criteria case did not match 'key in existing' and fell through to the
    reconcile path where it was deleted and recreated on EVERY run -- indefinite
    churn against the Graph API.

    The fix folds criteria case inside _create_rule_key itself, so a rule whose
    criteria differ only in case matches 'key in existing' and is left alone.

    Invariant: same criteria (case-insensitive), same action -> created=0,
    reconciled=0, failed=0, no API calls.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_case_only_difference_no_churn(self, mock_norm, mock_load):
        """Live UPPERCASE criteria + identical action -> no delete, no create, not reconciled."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "nintendo.net OR accounts.nintendo.com"},
                "action": {"forward": "games@example.com"},
            },
        ]
        # Live rule: same criteria in UPPERCASE, same action
        live_rule = {
            "id": "nintendo-rule",
            "criteria": {"from": "NINTENDO.NET OR ACCOUNTS.NINTENDO.COM"},
            "action": {"forward": "games@example.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.failed, 0)
        client.delete_filter.assert_not_called()
        client.create_filter.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_same_case_same_action_no_op(self, mock_norm, mock_load):
        """Exact match (same case, same action) is still a no-op -- contrast to case-only test."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        live_rule = {
            "id": "live-2",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "x@other.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.failed, 0)
        client.delete_filter.assert_not_called()
        client.create_filter.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_genuine_action_change_still_reconciles(self, mock_norm, mock_load):
        """A real action change (not just case) is still reconciled correctly.

        Regression guard: the case-normalised no-op check must not suppress
        a genuine reconcile where the action is actually different.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "nintendo.net"},
                "action": {"forward": "new@example.com"},
            },
        ]
        live_rule = {
            "id": "nintendo-rule",
            "criteria": {"from": "NINTENDO.NET"},
            "action": {"forward": "old@example.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.failed, 0)
        client.delete_filter.assert_called_once_with("nintendo-rule")
        client.create_filter.assert_called_once()


# ---------------------------------------------------------------------------
# dry_run with failure-path semantics
# ---------------------------------------------------------------------------


class TestReconcileDryRunFailurePaths(unittest.TestCase):
    """dry_run must report what the live run would ATTEMPT, not predict API outcomes.

    Honest limit: dry_run makes no API calls, so it cannot predict whether a
    delete or create will succeed.  A dry_run reconcile reports reconciled=N
    (what would be attempted), not failed=N (which requires live API calls to
    know).  This is documented behaviour, not a parity claim.

    Invariant: dry_run with a case-only difference -> no mutations, not reconciled.
    Invariant: dry_run with a genuine action change -> no mutations, reconciled=1.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_dry_run_case_only_no_reconcile(self, mock_norm, mock_load):
        """dry_run, case-only difference -> reconciled=0, no mutations."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "nintendo.net"},
                "action": {"forward": "games@example.com"},
            },
        ]
        live_rule = {
            "id": "nintendo-rule",
            "criteria": {"from": "NINTENDO.NET"},
            "action": {"forward": "games@example.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.created, 0)
        client.delete_filter.assert_not_called()
        client.create_filter.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_dry_run_genuine_action_change_reconcile_reported(self, mock_norm, mock_load):
        """dry_run, genuine action change -> reconciled=1, no mutations."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "nintendo.net"},
                "action": {"forward": "new@example.com"},
            },
        ]
        live_rule = {
            "id": "nintendo-rule",
            "criteria": {"from": "NINTENDO.NET"},
            "action": {"forward": "old@example.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.created, 0)
        client.delete_filter.assert_not_called()
        client.create_filter.assert_not_called()


# ---------------------------------------------------------------------------
# DATA-LOSS REGRESSION: case-only no-op + --delete-missing must NOT delete
# ---------------------------------------------------------------------------


class TestCaseOnlyNoOpDeleteMissing(unittest.TestCase):
    """--reconcile --delete-missing must NOT delete a live rule that already has
    the correct action when only the criteria case differs.

    Regression guard: introduced in d0df0e7.  The case-normalised no-op path
    returned (key, False, False, False) without recording the live rule id.
    _delete_missing_rules then compared each live rule's _canon_rule key
    (UPPERCASE criteria verbatim) against desired_keys (lowercase desired key);
    they never matched, and the live rule was deleted.

    The rule was already correct. This was outright data loss: reconcile with
    delete-missing turned a benign case discrepancy into a missing rule.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_case_only_no_op_not_deleted(self, mock_norm, mock_load):
        """reconcile=True, delete_missing=True, case-only diff -> nothing deleted, nothing created."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "nintendo.net OR accounts.nintendo.com"},
                "action": {"forward": "games@example.com"},
            },
        ]
        live_rule = {
            "id": "nintendo-rule",
            "criteria": {"from": "NINTENDO.NET OR ACCOUNTS.NINTENDO.COM"},
            "action": {"forward": "games@example.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.deleted, 0)
        self.assertEqual(envelope.payload.failed, 0)
        client.delete_filter.assert_not_called()
        client.create_filter.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_case_only_no_op_delete_missing_false_unchanged(self, mock_norm, mock_load):
        """delete_missing=False: case-only no-op is still a no-op (baseline)."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "nintendo.net OR accounts.nintendo.com"},
                "action": {"forward": "games@example.com"},
            },
        ]
        live_rule = {
            "id": "nintendo-rule",
            "criteria": {"from": "NINTENDO.NET OR ACCOUNTS.NINTENDO.COM"},
            "action": {"forward": "games@example.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, delete_missing=False, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.deleted, 0)
        client.delete_filter.assert_not_called()
        client.create_filter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
