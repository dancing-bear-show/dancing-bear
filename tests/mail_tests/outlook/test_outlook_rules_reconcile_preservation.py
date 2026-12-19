"""Outlook rules reconcile tests: preservation."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_reconcile_helpers import (
    _make_client,
    _sync_payload,
)


class TestSequencePreservation(unittest.TestCase):
    """When a live rule has a sequence number, reconcile must pass it through to
    create_filter so the replacement preserves its position in the chain.

    Regression guard: create_filter previously hardcoded sequence=1, so any
    reconcile moved the rule to position 1 and silently reordered all later
    rules.  Outlook inbox rules execute in sequence order; a reordering can
    cause later rules to never fire for matched mail (stopProcessingRules=True).
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_sequence_preserved_on_reconcile(self, mock_norm, mock_load):
        """create_filter receives sequence=5 when live rule had sequence=5."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            },
        ]
        live_rule = {
            "id": "rule-1",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
            "sequence": 5,
            "stopProcessingRules": False,
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.payload.reconciled, 1)
        # Verify create_filter was called with sequence=5 and stop_processing_rules=False
        client.create_filter.assert_called_once()
        call_kwargs = client.create_filter.call_args
        self.assertEqual(call_kwargs.kwargs.get("sequence"), 5)
        self.assertFalse(call_kwargs.kwargs.get("stop_processing_rules"))

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_sequence_none_falls_back_to_default(self, mock_norm, mock_load):
        """When live rule has no sequence (old cache), create_filter uses its default."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            },
        ]
        live_rule = {
            "id": "rule-1",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
            # no 'sequence' or 'stopProcessingRules' keys -- simulates old cache
        }
        client = _make_client(list_filters=[live_rule])
        payload = _sync_payload(client, reconcile=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.payload.reconciled, 1)
        client.create_filter.assert_called_once()
        call_kwargs = client.create_filter.call_args
        # None signals create_filter to use its own default (sequence=1)
        self.assertIsNone(call_kwargs.kwargs.get("sequence"))
        self.assertIsNone(call_kwargs.kwargs.get("stop_processing_rules"))


class TestIsEnabledPreservation(unittest.TestCase):
    """A DISABLED rule must not come back enabled after reconcile.

    ``create_filter`` hardcoded ``isEnabled: True`` and ``_map_rule`` never read
    it, so reconciling a rule the user had switched off in the Outlook UI silently
    re-enabled it -- it resumed acting on mail they had deliberately stopped.

    The YAML has no enable/disable directive, so there is no way for the config to
    express "keep this off"; the live rule's own state is the only source of
    truth. Same defect class as the ``sequence`` reset, raised in review on #359.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_disabled_rule_stays_disabled(self, mock_norm, mock_load):
        """isEnabled=False is passed through to the replacement."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            }
        ]
        live_rule = {
            "id": "disabled-rule",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
            "sequence": 4,
            "stopProcessingRules": True,
            "isEnabled": False,
        }
        client = _make_client(list_filters=[live_rule])

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, dry_run=False)
        )

        self.assertEqual(envelope.payload.reconciled, 1)
        client.create_filter.assert_called_once()
        self.assertIs(
            client.create_filter.call_args.kwargs.get("is_enabled"),
            False,
            "a rule the user disabled was silently re-enabled",
        )

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_enabled_rule_stays_enabled(self, mock_norm, mock_load):
        """Contrast: an enabled rule is recreated enabled."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            }
        ]
        live_rule = {
            "id": "enabled-rule",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
            "isEnabled": True,
        }
        client = _make_client(list_filters=[live_rule])

        OutlookRulesSyncProcessor().process(_sync_payload(client, reconcile=True, dry_run=False))

        self.assertIs(client.create_filter.call_args.kwargs.get("is_enabled"), True)

    def test_create_filter_defaults_to_enabled(self):
        """An ordinary create (no is_enabled passed) still produces an enabled rule.

        Guards backwards compatibility: every non-reconcile caller omits the
        argument, and a rule created disabled by default would silently do nothing.
        """
        from core.outlook._mail_labels import LabelsFiltersMixin

        host = MagicMock()
        host._build_rule_conditions.return_value = {"senderContains": ["a.example"]}
        host._build_rule_actions.return_value = {"assignCategories": ["Cat"]}
        with patch("core.outlook._mail_labels._requests") as mock_req:
            mock_req.return_value.post.return_value.json.return_value = {"id": "new"}
            LabelsFiltersMixin.create_filter(host, {"from": "a.example"}, {"addLabelIds": ["Cat"]})

        sent = mock_req.return_value.post.call_args.kwargs["json"]
        self.assertIs(sent["isEnabled"], True)
        self.assertEqual(sent["sequence"], 1)
        self.assertIs(sent["stopProcessingRules"], True)


# ---------------------------------------------------------------------------
# delete_failed + --delete-missing: the surviving rule must not be destroyed
# ---------------------------------------------------------------------------


class TestDeleteFailedDeleteMissing(unittest.TestCase):
    """After a failed reconcile delete, ``--delete-missing`` must not retry it.

    The reconcile delete raised, so no replacement was created and the live rule
    survives on its OLD action.  It is stale, but it works.

    An earlier version of this test asserted the opposite -- that
    ``--delete-missing`` *should* retry, and that a successful retry showing
    ``deleted=1`` was "honest".  The count was honest; the outcome was not. The
    retry is a delete with no accompanying create, so when it succeeds the rule
    vanishes entirely and the mailbox is left with NO rule for those criteria:
    mail that was being forwarded becomes unfiltered, reported as a
    routine-looking ``Deleted: 1``.

    A stale but functioning rule is strictly better than no rule. The correct
    recovery is a re-run once the API error clears, which ``Failed: 1`` prompts.

    This was raised in review on PR #359 and confirmed by probe: with the retry
    mocked to SUCCEED (rather than fail, as an earlier probe had it), the rule
    was deleted and never recreated.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_delete_failed_rule_is_not_deleted_by_delete_missing(self, mock_norm, mock_load):
        """delete_failed -> the surviving rule is protected; no second delete."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            },
        ]
        live_rule = {
            "id": "rule-fail",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
            "sequence": 1,
            "stopProcessingRules": True,
        }
        client = _make_client(list_filters=[live_rule])
        # Reconcile delete fails. Any LATER delete is left SUCCEEDING on purpose:
        # if --delete-missing retried, the rule would really be destroyed and the
        # call-count assertion below fails loudly. Forcing the retry to raise
        # would hide the defect behind an error, which is how the previous
        # version of this test passed while the rule was being lost.
        client.delete_filter.side_effect = [Exception("API error"), None]
        payload = _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        # Non-success so the command exits nonzero; payload keeps the tally.
        self.assertEqual(envelope.status, "error")
        self.assertEqual(envelope.payload.failed, 1)
        self.assertEqual(envelope.payload.reconciled, 0)
        # The rule still exists and was NOT deleted.
        self.assertEqual(envelope.payload.deleted, 0)
        self.assertEqual(
            client.delete_filter.call_count,
            1,
            "--delete-missing destroyed a rule whose replacement was never created",
        )
        # One rule in, one tally out.
        p = envelope.payload
        self.assertEqual(p.created + p.reconciled + p.deleted + p.failed, 1)
        # No create_filter since delete failed on reconcile path
        client.create_filter.assert_not_called()


# ---------------------------------------------------------------------------
# create_failed + --delete-missing: no spurious second delete
# ---------------------------------------------------------------------------


class TestCreateFailedDeleteMissing(unittest.TestCase):
    """After create_failed the reconcile delete already succeeded: the rule is gone.

    ``--delete-missing`` must therefore issue NO second delete for that id.  The
    id is added to the protected set, which is what keeps the tallies honest: one
    rule must produce exactly one tally (``failed``), never ``Failed: 1`` plus
    ``Deleted: 1``, which reads as two affected rules.

    The earlier version of this test asserted ``deleted == 0`` while forcing the
    second delete to raise (``side_effect = [None, Exception("404")]``).  That
    passed for the wrong reason -- the count was 0 because the test made the call
    fail, not because no call was made -- so it held while the double-count
    defect was live, and could not tell the two behaviours apart.  Assert the
    call count, not just the tally.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_create_failed_issues_no_second_delete(self, mock_norm, mock_load):
        """create_failed -> the deleted id is protected; delete_missing skips it."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            },
        ]
        live_rule = {
            "id": "rule-gone",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
            "sequence": 1,
            "stopProcessingRules": True,
        }
        client = _make_client(list_filters=[live_rule])
        # The reconcile delete succeeds; the replacement create then fails.
        # delete_filter is deliberately left succeeding for any further call, so
        # a spurious second delete would be COUNTED and fail this test loudly
        # rather than being masked by a forced 404.
        client.create_filter.side_effect = Exception("API error")
        payload = _sync_payload(client, reconcile=True, delete_missing=True, dry_run=False)

        envelope = OutlookRulesSyncProcessor().process(payload)

        # Non-success so the command exits nonzero; payload keeps the tally.
        self.assertEqual(envelope.status, "error")
        self.assertEqual(envelope.payload.failed, 1)
        self.assertEqual(envelope.payload.reconciled, 0)
        # The rule is already gone: no second delete, and no second tally.
        self.assertEqual(envelope.payload.deleted, 0)
        self.assertEqual(
            client.delete_filter.call_count,
            1,
            "--delete-missing issued a redundant delete for an already-deleted rule",
        )
        # One rule in, one tally out.
        p = envelope.payload
        self.assertEqual(p.created + p.reconciled + p.deleted + p.failed, 1)


# ---------------------------------------------------------------------------
# CLI: --reconcile is registered on rules.plan
# ---------------------------------------------------------------------------


class TestRulesPlanCLIReconcileFlag(unittest.TestCase):
    """rules.plan --reconcile must be a registered CLI flag.

    Regression guard: before this fix, rules.plan had no --reconcile flag.
    A user following plan->dry-run->apply could not preview reconcile changes.
    """

    def test_reconcile_flag_registered_on_rules_plan(self):
        """Parsing rules.plan --reconcile does not raise an error."""
        from core.cli_framework import CLIApp
        from mail.cli.cmd_outlook import register_outlook_commands

        app = CLIApp("mail")
        register_outlook_commands(app)
        # Build the actual parser
        parser = app.build_parser()
        # rules.plan is a dotted subcommand; parse it
        ns = parser.parse_args(
            [
                "outlook",
                "rules.plan",
                "--config",
                "/dev/null",
                "--client-id",
                "x",
                "--reconcile",
            ]
        )
        self.assertTrue(ns.reconcile, "--reconcile not parsed correctly on rules.plan")


if __name__ == "__main__":
    unittest.main()
