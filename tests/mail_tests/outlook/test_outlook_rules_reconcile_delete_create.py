"""Outlook rules reconcile tests: delete create."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_reconcile_helpers import (
    _make_client,
    _sync_payload,
)

# ---------------------------------------------------------------------------
# --delete-missing combined with reconcile -- no double-delete
# ---------------------------------------------------------------------------


class TestReconcileWithDeleteMissing(unittest.TestCase):
    """Reconciliation and --delete-missing must not double-delete.

    Regression guard: a reconciled rule is already deleted from the mailbox by
    _create_rule_if_new. _delete_missing_rules must skip it so it is not passed
    to delete_filter a second time. Without the reconciled_rule_ids exclusion,
    the second call would 404 silently, but the deleted count would be wrong
    (over-counted) and the API would be called unnecessarily.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_reconciled_rule_not_double_deleted(self, mock_norm, mock_load):
        """A reconciled rule is NOT passed to delete_filter by _delete_missing_rules."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        live_rule = {
            "id": "live-rule-1",
            "criteria": {"from": "news@example.com"},
            "action": {"addLabelIds": ["old-label-id"]},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False, delete_missing=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.deleted, 0)
        # delete_filter called exactly once (from reconcile, not delete-missing)
        client.delete_filter.assert_called_once_with("live-rule-1")

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_stale_unreconciled_rule_deleted_by_delete_missing(self, mock_norm, mock_load):
        """A stale rule with no matching desired criteria IS deleted by --delete-missing."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "keep@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        stale_rule = {
            "id": "stale-rule",
            "criteria": {"from": "gone@example.com"},
            "action": {"forward": "y@other.com"},
        }
        client = _make_client(list_filters=[stale_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False, delete_missing=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.deleted, 1)
        client.delete_filter.assert_called_once_with("stale-rule")

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_correct_final_count_mixed(self, mock_norm, mock_load):
        """Mixed scenario: one reconcile, one stale delete, one genuinely new rule."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            # Reconcile: same criteria as live, different action
            {"match": {"from": "change@example.com"}, "action": {"forward": "new@other.com"}},
            # New: no matching live rule
            {"match": {"from": "brand-new@example.com"}, "action": {"forward": "n@other.com"}},
        ]
        reconcile_live = {
            "id": "reconcile-rule",
            "criteria": {"from": "change@example.com"},
            "action": {"addLabelIds": ["old"]},
        }
        stale_live = {
            "id": "stale-rule",
            "criteria": {"from": "stale@example.com"},
            "action": {"forward": "old@other.com"},
        }
        client = _make_client(list_filters=[reconcile_live, stale_live])
        payload = _sync_payload(client, reconcile=True, dry_run=False, delete_missing=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.created, 1)
        self.assertEqual(envelope.payload.deleted, 1)
        # delete_filter: 1 reconcile + 1 delete-missing = 2 total
        self.assertEqual(client.delete_filter.call_count, 2)
        # create_filter: 1 reconcile + 1 new = 2 total
        self.assertEqual(client.create_filter.call_count, 2)


# ---------------------------------------------------------------------------
# dry_run=True -- preview agrees with live run
# ---------------------------------------------------------------------------


class TestReconcileDryRun(unittest.TestCase):
    """dry_run=True must report the same counts as the live run without mutating.

    Regression guard: this PR fixed four preview/apply divergences. The dry-run
    path must never call create_filter or delete_filter.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_dry_run_reports_reconcile_without_mutating(self, mock_norm, mock_load):
        """dry_run reconcile: reconciled=1, no mutating API calls."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        live_rule = {
            "id": "live-rule-1",
            "criteria": {"from": "news@example.com"},
            "action": {"addLabelIds": ["old-label-id"]},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.created, 0)
        # No mutations in dry-run
        client.create_filter.assert_not_called()
        client.delete_filter.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_dry_run_delete_missing_no_mutations(self, mock_norm, mock_load):
        """dry_run + delete_missing: counts stale rules without calling delete_filter."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "keep@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        stale_rule = {
            "id": "stale-rule",
            "criteria": {"from": "stale@example.com"},
            "action": {"forward": "old@other.com"},
        }
        client = _make_client(list_filters=[stale_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=True, delete_missing=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.deleted, 1)
        client.delete_filter.assert_not_called()
        client.create_filter.assert_not_called()


# ---------------------------------------------------------------------------
# Defect A: delete fails -> no create, failure visible
# ---------------------------------------------------------------------------


class TestReconcileDeleteFails(unittest.TestCase):
    """When delete_filter raises during reconcile, no create must follow.

    Regression guard: the original bare-except swallowed delete failures and
    proceeded to create anyway, leaving the mailbox with two rules for the same
    criteria.  Worse, the stale rule's id was added to reconciled_rule_ids and
    excluded from --delete-missing, protecting the duplicate from cleanup.

    Invariant: a failed delete -> failed count incremented, create not called,
    reconciled not incremented.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_delete_fails_no_create_not_reconciled(self, mock_norm, mock_load):
        """delete_filter raises -> create_filter NOT called, reconciled=0, failed=1."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "new@other.com"}},
        ]
        live_rule = {
            "id": "live-rule-1",
            "criteria": {"from": "news@example.com"},
            "action": {"addLabelIds": ["old-label-id"]},
        }
        client = _make_client(list_filters=[live_rule])
        client.delete_filter.side_effect = RuntimeError("Graph API 503")

        payload = _sync_payload(client, reconcile=True, dry_run=False)
        envelope = OutlookRulesSyncProcessor().process(payload)

        # A reconcile failure must NOT report success: run_pipeline maps
        # status="success" to exit code 0, so a scripted run would see a clean
        # exit after a rule was lost. The payload is still attached so the tally
        # (the recovery information) survives.
        self.assertEqual(envelope.status, "error")
        self.assertIsNotNone(envelope.payload, "tally must survive the failure")
        # Delete failed: must not be counted as reconciled
        self.assertEqual(envelope.payload.reconciled, 0)
        # Failed count must reflect the partial failure
        self.assertEqual(envelope.payload.failed, 1)
        # create_filter must NOT have been called (no duplicate)
        client.create_filter.assert_not_called()
        # delete_filter was attempted once
        client.delete_filter.assert_called_once_with("live-rule-1")


# ---------------------------------------------------------------------------
# Defect B: create fails after delete -> rule is lost, failure visible
# ---------------------------------------------------------------------------


class TestReconcileCreateFails(unittest.TestCase):
    """When create_filter raises after a successful delete, the rule is lost.

    This is the most severe failure path: the live rule is gone, the
    replacement was never created, yet the original code reported reconciled=1.
    Silent data loss reported as success.

    The fix does not retry or re-create -- the live rule is already gone and
    re-creating it from the stale live copy would resurrect an outdated action.
    Instead the failure is surfaced as failed=1 so the user knows to investigate
    and re-run after the transient Graph API error clears.

    Dry-run honest limit: dry_run cannot predict create failures because it makes
    no API calls.  It reports what the live run would attempt, not whether those
    attempts succeed.

    Invariant: a successful delete followed by a failed create -> reconciled=0,
    failed=1, and the create failure is not hidden.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_create_fails_after_delete_not_reconciled_failed_visible(self, mock_norm, mock_load):
        """delete_filter succeeds, create_filter raises -> reconciled=0, failed=1."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "new@other.com"}},
        ]
        live_rule = {
            "id": "live-rule-1",
            "criteria": {"from": "news@example.com"},
            "action": {"addLabelIds": ["old-label-id"]},
        }
        client = _make_client(list_filters=[live_rule])
        client.create_filter.side_effect = RuntimeError("Graph API 503")

        payload = _sync_payload(client, reconcile=True, dry_run=False)
        envelope = OutlookRulesSyncProcessor().process(payload)

        # The rule is GONE (delete succeeded, create raised). Exiting 0 here is
        # what let a lost rule look like a clean run; status must be non-success
        # while the payload keeps the tally for recovery.
        self.assertEqual(envelope.status, "error")
        self.assertIsNotNone(envelope.payload, "tally must survive the failure")
        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.failed, 1)
        # delete was attempted
        client.delete_filter.assert_called_once_with("live-rule-1")
        # create was attempted (and failed)
        client.create_filter.assert_called_once()


if __name__ == "__main__":
    unittest.main()
