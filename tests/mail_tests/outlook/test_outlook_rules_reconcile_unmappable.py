"""Outlook rules reconcile tests: unmappable."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from mail.outlook.processors_rules_plan import OutlookRulesPlanProcessor
from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_reconcile_helpers import (
    _make_client,
    _plan_payload,
    _sync_payload,
)


class TestUnmappableConditionsAreNotRewritten(unittest.TestCase):
    """A live rule with Graph conditions this codebase cannot express is untouched.

    Graph supports conditions (``bodyContains``, ``hasAttachments``,
    ``importance``, ``sentToMe``, ...) that ``_build_rule_conditions`` never
    writes and ``_map_rule`` never parses.  ``_criteria_key`` keys on
    from/to/subject only, so a UI-created rule scoped by sender AND body looks
    identical to a sender-only rule.

    Reconcile recreates by delete+create from the mapped criteria, so rewriting
    such a rule DROPS the extra condition and the replacement matches *more* mail
    than the original -- "from bank.example AND body contains 'wire transfer'"
    becomes every message from that sender.  Broadening a filter unasked is the
    dangerous direction, so these rules are left exactly as they are.

    Three distinct protections are required and each was verified by probe:
      1. not reconciled (no delete+create),
      2. no second rule created beside it (which would be worse -- two rules on
         the same mail when the user asked for one),
      3. not deleted by ``--delete-missing``.

    (3) is the subtle one: skipping the desired spec contributes no key to
    ``desired_keys``, and ``_delete_missing_rules`` deletes exactly those live
    rules whose canon key is absent from that set -- so skipping ALONE marked the
    rule stale and deleted it. A first cut of this fix returned None and probed
    as ``deleted=1``: one data-loss path traded for another.
    """

    LIVE_RULE = {
        "id": "ui-rule",
        "criteria": {"from": "bank.example"},
        "action": {"forward": "old@other.com"},
        "sequence": 3,
        "stopProcessingRules": False,
        "unmappedConditions": ["bodyContains"],
    }
    DESIRED = [
        {
            "match": {"from": "bank.example"},
            "action": {"forward": "new@other.com"},
        }
    ]

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_not_reconciled_and_no_duplicate_created(self, mock_norm, mock_load):
        """Reconcile neither rewrites the rule nor creates a second one."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = list(self.DESIRED)
        client = _make_client(list_filters=[dict(self.LIVE_RULE)])

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, dry_run=False)
        )

        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.created, 0)
        self.assertEqual(envelope.payload.failed, 0)
        self.assertEqual(
            client.delete_filter.call_count,
            0,
            "reconcile deleted a rule whose extra condition it cannot recreate",
        )
        self.assertEqual(
            client.create_filter.call_count,
            0,
            "a second, broader rule was created beside the protected one",
        )

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_delete_missing_does_not_delete_it(self, mock_norm, mock_load):
        """--delete-missing must not treat the protected rule as stale."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = list(self.DESIRED)
        client = _make_client(list_filters=[dict(self.LIVE_RULE)])

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)
        )

        self.assertEqual(envelope.payload.deleted, 0)
        self.assertEqual(
            client.delete_filter.call_count,
            0,
            "--delete-missing deleted a rule the reconcile pass deliberately skipped",
        )

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_plan_agrees_with_sync_and_promises_nothing(self, mock_norm, mock_load):
        """plan --reconcile reports no action, matching sync --reconcile --dry-run."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = list(self.DESIRED)

        plan_client = _make_client(list_filters=[dict(self.LIVE_RULE)])
        plan_env = OutlookRulesPlanProcessor().process(_plan_payload(plan_client, reconcile=True))
        sync_client = _make_client(list_filters=[dict(self.LIVE_RULE)])
        sync_env = OutlookRulesSyncProcessor().process(
            _sync_payload(sync_client, reconcile=True, dry_run=True)
        )

        self.assertEqual(plan_env.payload.plan_items, [])
        self.assertEqual(plan_env.payload.would_create, sync_env.payload.created)
        self.assertEqual(plan_env.payload.would_reconcile, sync_env.payload.reconciled)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_non_reconcile_path_unchanged(self, mock_norm, mock_load):
        """Without --reconcile the skip does not apply; default behaviour stands.

        Contrast case: the protection is reconcile-only. On the default path an
        action change has always been treated as a brand-new rule, and that must
        not change -- otherwise this fix would quietly disable rule creation for
        anyone whose mailbox has a UI-created rule.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = list(self.DESIRED)
        client = _make_client(list_filters=[dict(self.LIVE_RULE)])

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=False, dry_run=False)
        )

        self.assertEqual(envelope.payload.created, 1)
        self.assertEqual(client.create_filter.call_count, 1)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_protected_even_when_a_mappable_sibling_matches_first(self, mock_norm, mock_load):
        """An unmappable rule is protected because it EXISTS, not because a spec hit it.

        Regression on a hole in the first cut of this protection. Protection was
        recorded per desired spec inside ``_create_rule_if_new``, so an earlier
        branch returning first skipped it entirely. With an unmappable rule AND a
        mappable sibling sharing criteria, the sibling's exact key is already in
        ``existing``, so the function returned at the ``key in existing`` branch,
        the unmappable id never entered the protected set, and ``--delete-missing``
        deleted the very rule the skip exists to preserve.

        Probed before the fix: ``deleted ids: ['unmappable']``.

        Reconcile can never faithfully recreate these rules, so deleting one is
        unconditional data loss -- the protected set is therefore seeded from the
        index up front rather than per spec.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "bank.example"},
                "action": {"forward": "new@other.com"},
            }
        ]
        live = [
            {
                "id": "unmappable",
                "criteria": {"from": "bank.example"},
                "action": {"forward": "old@other.com"},
                "unmappedConditions": ["bodyContains"],
            },
            {
                # Same criteria, and ALREADY the desired action, so this one
                # matches on the exact-key branch before any unmappable check.
                "id": "mappable-sibling",
                "criteria": {"from": "bank.example"},
                "action": {"forward": "new@other.com"},
                "unmappedConditions": [],
            },
        ]
        client = _make_client(list_filters=[dict(r) for r in live])

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)
        )

        deleted_ids = [c.args[0] for c in client.delete_filter.call_args_list]
        self.assertNotIn(
            "unmappable",
            deleted_ids,
            "the unmappable rule was deleted despite the reconcile skip",
        )
        self.assertEqual(envelope.payload.deleted, 0)
        # The sibling already implements the desired action: nothing to do at all.
        self.assertEqual(deleted_ids, [])
        self.assertEqual(client.create_filter.call_count, 0)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_all_unmappable_duplicates_are_protected(self, mock_norm, mock_load):
        """Two unmappable rules sharing a criteria key are BOTH protected.

        The index keeps every id per key, not just the first: protection is per
        rule, since each is individually impossible to recreate faithfully.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "bank.example"},
                "action": {"forward": "new@other.com"},
            }
        ]
        live = [
            {
                "id": "unmappable-a",
                "criteria": {"from": "bank.example"},
                "action": {"forward": "a@other.com"},
                "unmappedConditions": ["bodyContains"],
            },
            {
                "id": "unmappable-b",
                "criteria": {"from": "bank.example"},
                "action": {"forward": "b@other.com"},
                "unmappedConditions": ["hasAttachments"],
            },
        ]
        client = _make_client(list_filters=[dict(r) for r in live])

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)
        )

        self.assertEqual(
            [c.args[0] for c in client.delete_filter.call_args_list],
            [],
            "an unmappable duplicate was deleted; only the first was protected",
        )
        self.assertEqual(envelope.payload.deleted, 0)

    def test_map_rule_reports_unmapped_conditions(self):
        """_map_rule records the Graph condition keys it could not represent.

        Unit-level guard on the marker the protections depend on: if _map_rule
        stops reporting it, every protection above silently becomes a no-op while
        still passing its own assertions.
        """
        from core.outlook._mail_labels import LabelsFiltersMixin

        raw = {
            "id": "ui-rule",
            "conditions": {
                "senderContains": ["bank.example"],
                "bodyContains": ["wire transfer"],
                "hasAttachments": True,
            },
            "actions": {"forwardTo": [{"emailAddress": {"address": "x@y.com"}}]},
        }
        mapped = LabelsFiltersMixin._map_rule(MagicMock(), raw)

        self.assertEqual(mapped["unmappedConditions"], ["bodyContains", "hasAttachments"])
        # The mappable part still round-trips.
        self.assertEqual(mapped["criteria"], {"from": "bank.example"})

    def test_map_rule_reports_unmapped_actions_too(self):
        """Unsupported ACTION keys are reported alongside unsupported conditions.

        Raised in review: the first cut tracked only conditions, but
        ``_build_rule_actions`` writes back just categories/forward/move, so a
        rule with ``markAsRead``, ``delete`` or ``copyToFolder`` reported
        ``unmappedConditions=[]`` and was reconciled freely -- coming back without
        that action. Sharper than the conditions case: a rule that categorises AND
        deletes would be recreated as categorise-only.
        """
        from core.outlook._mail_labels import LabelsFiltersMixin

        raw = {
            "id": "ui-rule",
            "conditions": {"senderContains": ["spam.example"]},
            "actions": {"assignCategories": ["Junk"], "markAsRead": True, "delete": True},
        }
        mapped = LabelsFiltersMixin._map_rule(MagicMock(), raw)

        self.assertEqual(mapped["unmappedConditions"], ["delete", "markAsRead"])
        # The mappable part is still parsed.
        self.assertEqual(mapped["action"], {"addLabelIds": ["Junk"]})

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_rule_with_unmapped_action_is_not_reconciled(self, mock_norm, mock_load):
        """A rule whose action includes `delete` is left entirely alone."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "spam.example"},
                "action": {"add": ["Junk", "Extra"]},
            }
        ]
        live_rule = {
            "id": "del-rule",
            "criteria": {"from": "spam.example"},
            "action": {"addLabelIds": ["cat-junk"]},
            "unmappedConditions": ["delete", "markAsRead"],
        }
        client = _make_client(
            list_filters=[live_rule], name_to_id={"Junk": "cat-junk", "Extra": "cat-extra"}
        )

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)
        )

        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.deleted, 0)
        self.assertEqual(
            client.delete_filter.call_count,
            0,
            "a rule that deletes mail was rewritten without its delete action",
        )
        self.assertEqual(client.create_filter.call_count, 0)

    def test_map_rule_reports_exceptions_as_unmappable(self):
        """Graph ``exceptions`` are reported -- the third unmappable surface.

        Raised in review after the conditions and actions fixes. This format has no
        representation for exceptions AT ALL, so every key contributes rather than
        a set difference: a rule reading "categorise newsletters, except ones titled
        URGENT" lost the exception entirely and came back acting on URGENT mail too.

        Keys are prefixed ``exceptions.`` so a diagnostic cannot confuse
        ``exceptions.subjectContains`` with the condition of the same name.
        """
        from core.outlook._mail_labels import LabelsFiltersMixin

        raw = {
            "id": "exc-rule",
            "conditions": {"senderContains": ["newsletter.example"]},
            "exceptions": {"subjectContains": ["URGENT"]},
            "actions": {"assignCategories": ["News"]},
        }
        mapped = LabelsFiltersMixin._map_rule(MagicMock(), raw)

        self.assertEqual(mapped["unmappedConditions"], ["exceptions.subjectContains"])

    def test_map_rule_ignores_an_empty_exceptions_object(self):
        """An empty ``exceptions`` dict must not false-positive.

        Graph may return the key with no content; treating that as unmappable
        would freeze reconciliation for ordinary rules.
        """
        from core.outlook._mail_labels import LabelsFiltersMixin

        raw = {
            "id": "plain",
            "conditions": {"senderContains": ["a.example"]},
            "exceptions": {},
            "actions": {"assignCategories": ["Cat"]},
        }
        mapped = LabelsFiltersMixin._map_rule(MagicMock(), raw)

        self.assertEqual(mapped["unmappedConditions"], [])

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_rule_with_exceptions_is_not_reconciled(self, mock_norm, mock_load):
        """A rule carrying an exception is left entirely alone."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "newsletter.example"},
                "action": {"add": ["News", "Extra"]},
            }
        ]
        live_rule = {
            "id": "exc-rule",
            "criteria": {"from": "newsletter.example"},
            "action": {"addLabelIds": ["cat-news"]},
            "unmappedConditions": ["exceptions.subjectContains"],
        }
        client = _make_client(
            list_filters=[live_rule],
            name_to_id={"News": "cat-news", "Extra": "cat-extra"},
        )

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)
        )

        self.assertEqual(envelope.payload.reconciled, 0)
        self.assertEqual(envelope.payload.deleted, 0)
        self.assertEqual(
            client.delete_filter.call_count,
            0,
            "a rule with an exception was rewritten without it, broadening what it acts on",
        )
        self.assertEqual(client.create_filter.call_count, 0)

    def test_map_rule_reports_empty_list_for_fully_mappable_rule(self):
        """A rule using only from/to/subject reports no unmapped conditions."""
        from core.outlook._mail_labels import LabelsFiltersMixin

        raw = {
            "id": "ordinary",
            "conditions": {
                "senderContains": ["a.example"],
                "subjectContains": ["invoice"],
            },
            "actions": {"assignCategories": ["Cat"]},
        }
        mapped = LabelsFiltersMixin._map_rule(MagicMock(), raw)

        self.assertEqual(mapped["unmappedConditions"], [])


if __name__ == "__main__":
    unittest.main()
