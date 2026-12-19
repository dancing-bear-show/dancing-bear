"""Outlook rules reconcile tests: criteria."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from mail.outlook.processors_rules_helpers import _criteria_key, _norm_criteria_field
from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_reconcile_helpers import (
    _make_client,
    _sync_payload,
)

# ---------------------------------------------------------------------------
# _norm_criteria_field -- unit tests for the normalisation primitive
# ---------------------------------------------------------------------------


class TestNormCriteriaField(unittest.TestCase):
    """Unit tests for the OR-list normalisation helper."""

    def test_none_returns_none(self):
        """None input -> None output, preserving None-comparable key slots."""
        self.assertIsNone(_norm_criteria_field(None))

    def test_single_token_is_case_folded(self):
        """Single-value field is case-folded to a one-element tuple."""
        self.assertEqual(_norm_criteria_field("EXAMPLE.COM"), ("example.com",))

    def test_or_list_is_split_sorted_folded(self):
        """OR-joined list is split, stripped, case-folded, and sorted.

        Guards the primary case-insensitive matching requirement: live rules
        store criteria in UPPERCASE; desired rules use lowercase. Without this
        normalisation every live rule would look like a new rule and reconcile
        would create a duplicate instead of matching.
        """
        result = _norm_criteria_field("NINTENDO.NET OR ACCOUNTS.NINTENDO.COM")
        self.assertEqual(result, ("accounts.nintendo.com", "nintendo.net"))

    def test_or_list_with_extra_whitespace(self):
        """Extra whitespace around OR is tolerated via strip()."""
        result = _norm_criteria_field("A.COM  OR  B.COM")
        self.assertEqual(result, ("a.com", "b.com"))

    def test_order_insensitive(self):
        """Two fields listing the same senders in different order compare equal."""
        r1 = _norm_criteria_field("B.COM OR A.COM")
        r2 = _norm_criteria_field("A.COM OR B.COM")
        self.assertEqual(r1, r2)


# ---------------------------------------------------------------------------
# _criteria_key -- case-insensitive criteria matching
# ---------------------------------------------------------------------------


class TestCriteriaKey(unittest.TestCase):
    """_criteria_key must produce identical output for UPPERCASE live criteria
    and lowercase desired criteria.

    Regression guard: without case-insensitive normalisation the reconcile index
    would never match any live rule, effectively turning --reconcile into a
    no-op that still creates duplicate rules.
    """

    def test_uppercase_and_lowercase_produce_same_key(self):
        """NINTENDO.NET (live) and nintendo.net (desired) hash to the same key."""
        live_crit = {"from": "NINTENDO.NET OR ACCOUNTS.NINTENDO.COM"}
        desired_crit = {"from": "nintendo.net OR accounts.nintendo.com"}
        self.assertEqual(_criteria_key(live_crit), _criteria_key(desired_crit))

    def test_none_fields_match_none_fields(self):
        """Criteria with no 'to' or 'subject' fields compare equal across cases."""
        c1 = {"from": "SENDER@EXAMPLE.COM", "to": None, "subject": None}
        c2 = {"from": "sender@example.com"}
        self.assertEqual(_criteria_key(c1), _criteria_key(c2))

    def test_different_criteria_do_not_collide(self):
        """Different sender lists produce different keys."""
        c1 = {"from": "a@example.com"}
        c2 = {"from": "b@example.com"}
        self.assertNotEqual(_criteria_key(c1), _criteria_key(c2))


# ---------------------------------------------------------------------------
# Reconcile OFF -- existing behaviour unchanged
# ---------------------------------------------------------------------------


class TestReconcileOff(unittest.TestCase):
    """When reconcile=False (the default), an action change is seen as a new rule.

    Regression guard: the --reconcile flag must be opt-in.  A user running
    today's `rules.sync` must not get different deletion behaviour.  If this
    test starts failing it means reconciliation was made the default and the
    opt-in contract was broken.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_action_change_creates_new_rule_without_reconcile(self, mock_norm, mock_load):
        """Without --reconcile, an action-changed rule is created as new; old one is not deleted."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        live_rule = {
            "id": "live-rule-1",
            "criteria": {"from": "news@example.com"},
            "action": {"addLabelIds": ["label-99"]},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=False, dry_run=False, delete_missing=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        # Without reconcile, the desired rule looks new -> created=1
        self.assertEqual(envelope.payload.created, 1)
        self.assertEqual(envelope.payload.reconciled, 0)
        # A fresh create_filter call is made for the desired rule
        client.create_filter.assert_called_once()
        # delete_filter was NOT called -- the stale live rule survives
        client.delete_filter.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_action_same_no_op_without_reconcile(self, mock_norm, mock_load):
        """Without --reconcile, a matching rule is a no-op (no create, no delete)."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        live_rule = {
            "id": "live-rule-2",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "x@other.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=False, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.reconciled, 0)
        client.create_filter.assert_not_called()
        client.delete_filter.assert_not_called()


# ---------------------------------------------------------------------------
# Reconcile ON -- action-change case
# ---------------------------------------------------------------------------


class TestReconcileActionChange(unittest.TestCase):
    """With --reconcile, a criteria match with a different action is updated.

    The live rule is deleted and recreated with the desired action.
    Exactly one rule remains for those criteria after the operation.

    This is the primary use case: the keepInInbox work changed moveToFolderId
    rules to addLabelIds rules, so every affected rule would otherwise be
    created as new and the stale one would survive (without --delete-missing).
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_action_change_reconciles_rule(self, mock_norm, mock_load):
        """criteria match + action change + reconcile=True -> reconciled=1, no orphan."""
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
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        # created=0 because this was a reconcile, not a net-new rule
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.reconciled, 1)
        # delete_filter was called for the stale rule
        client.delete_filter.assert_called_once_with("live-rule-1")
        # create_filter was called once for the desired action
        client.create_filter.assert_called_once()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_action_same_no_reconcile_needed(self, mock_norm, mock_load):
        """criteria match + action same + reconcile=True -> no-op (created=0, reconciled=0)."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"forward": "x@other.com"}},
        ]
        live_rule = {
            "id": "live-rule-2",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "x@other.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.reconciled, 0)
        client.create_filter.assert_not_called()
        client.delete_filter.assert_not_called()


# ---------------------------------------------------------------------------
# Case-insensitive criteria matching
# ---------------------------------------------------------------------------


class TestReconcileCaseInsensitive(unittest.TestCase):
    """Live criteria UPPERCASE must match desired criteria lowercase.

    Regression guard: live rules store criteria like 'NINTENDO.NET OR
    ACCOUNTS.NINTENDO.COM'; the derive step emits lowercase.  Without
    case-insensitive normalisation the reconcile index would never match and
    every affected rule would be treated as new, creating duplicates.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_uppercase_live_matches_lowercase_desired(self, mock_norm, mock_load):
        """UPPERCASE live criteria and lowercase desired criteria reconcile correctly."""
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
            "action": {"addLabelIds": ["old-label"]},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.created, 0)
        # Stale rule deleted, desired rule created
        client.delete_filter.assert_called_once_with("nintendo-rule")
        client.create_filter.assert_called_once()


# ---------------------------------------------------------------------------
# Duplicate live criteria handling
# ---------------------------------------------------------------------------


class TestReconcileDuplicateLiveCriteria(unittest.TestCase):
    """When two live rules share criteria, only the first is reconciled.

    The second is left in 'existing' with its old canon key and is eligible
    for --delete-missing.  This is the correct behaviour: duplicate live rules
    were observed in real mailboxes, and reconciling only the first prevents
    the reconcile path from creating multiple rules for the same criteria.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_first_duplicate_reconciled_second_ignored_by_reconcile(self, mock_norm, mock_load):
        """Two live rules sharing criteria: first is reconciled, second is not."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "dup@example.com"}, "action": {"forward": "new@example.com"}},
        ]
        live_rule_a = {
            "id": "dup-rule-a",
            "criteria": {"from": "dup@example.com"},
            "action": {"addLabelIds": ["old-label-1"]},
        }
        live_rule_b = {
            "id": "dup-rule-b",
            "criteria": {"from": "dup@example.com"},
            "action": {"addLabelIds": ["old-label-2"]},
        }
        client = _make_client(list_filters=[live_rule_a, live_rule_b])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        # Exactly one reconcile happened
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.created, 0)
        # Only one delete_filter call was made (the reconciled rule)
        self.assertEqual(client.delete_filter.call_count, 1)
        # create_filter called once for the desired action
        client.create_filter.assert_called_once()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_second_duplicate_deleted_by_delete_missing(self, mock_norm, mock_load):
        """Second duplicate survives reconcile but is deleted by --delete-missing.

        Regression guard: --delete-missing must not double-delete a rule that
        reconciliation already handled.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "dup@example.com"}, "action": {"forward": "new@example.com"}},
        ]
        live_rule_a = {
            "id": "dup-rule-a",
            "criteria": {"from": "dup@example.com"},
            "action": {"addLabelIds": ["old-label-1"]},
        }
        live_rule_b = {
            "id": "dup-rule-b",
            "criteria": {"from": "dup@example.com"},
            "action": {"addLabelIds": ["old-label-2"]},
        }
        client = _make_client(list_filters=[live_rule_a, live_rule_b])
        payload = _sync_payload(client, reconcile=True, dry_run=False, delete_missing=True)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)
        # The second duplicate is deleted by delete_missing
        self.assertEqual(envelope.payload.deleted, 1)
        # Total delete calls: 1 reconcile + 1 delete-missing = 2
        self.assertEqual(client.delete_filter.call_count, 2)


if __name__ == "__main__":
    unittest.main()
