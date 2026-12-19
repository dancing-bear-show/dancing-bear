"""Outlook rules reconcile tests: plan parity."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from mail.outlook.consumers import OutlookRulesSyncPayload
from mail.outlook.processors_rules_plan import OutlookRulesPlanProcessor
from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_reconcile_helpers import (
    _make_client,
    _plan_payload,
    _sync_payload,
)

# ---------------------------------------------------------------------------
# PLAN PREVIEW: --reconcile flag on rules.plan
# ---------------------------------------------------------------------------


class TestPlanReconcilePreview(unittest.TestCase):
    """rules.plan --reconcile must report 'Would reconcile' for rules that would
    be deleted and recreated, not 'Would create'.

    Regression guard: before this fix, rules.plan had no --reconcile flag.
    Running plan showed 'Would create' lines for rules with changed actions;
    running sync --reconcile deleted and recreated them.  The plan/apply
    discrepancy meant the documented plan->dry-run->apply discipline could not
    be followed safely.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_plan_reconcile_shows_would_reconcile(self, mock_norm, mock_load):
        """Plan with --reconcile shows 'Would reconcile' not 'Would create' for action changes."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            },
        ]
        live_rule = {
            "id": "rule-99",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _plan_payload(client, reconcile=True)

        envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.would_create, 0)
        self.assertEqual(envelope.payload.would_reconcile, 1)
        self.assertEqual(len(envelope.payload.plan_items), 1)
        self.assertIn("Would reconcile", envelope.payload.plan_items[0])
        self.assertIn("rule-99", envelope.payload.plan_items[0])

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_plan_no_reconcile_shows_would_create(self, mock_norm, mock_load):
        """Plan WITHOUT --reconcile still shows 'Would create' for action changes (opt-in guard)."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "news@example.com"},
                "action": {"forward": "new@other.com"},
            },
        ]
        live_rule = {
            "id": "rule-99",
            "criteria": {"from": "news@example.com"},
            "action": {"forward": "old@other.com"},
        }
        client = _make_client(list_filters=[live_rule])
        payload = _plan_payload(client, reconcile=False)

        envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.would_create, 1)
        self.assertEqual(envelope.payload.would_reconcile, 0)
        self.assertIn("Would create", envelope.payload.plan_items[0])
        self.assertNotIn("Would reconcile", envelope.payload.plan_items[0])

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_plan_case_only_no_op_not_reported(self, mock_norm, mock_load):
        """Plan --reconcile with case-only diff emits NO plan items (rule already correct)."""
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
        payload = _plan_payload(client, reconcile=True)

        envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.would_create, 0)
        self.assertEqual(envelope.payload.would_reconcile, 0)
        self.assertEqual(envelope.payload.plan_items, [])


# ---------------------------------------------------------------------------
# PLAN/SYNC PARITY: plan --reconcile and sync --dry-run agree
# ---------------------------------------------------------------------------


class TestPlanSyncParity(unittest.TestCase):
    """rules.plan --reconcile and rules.sync --reconcile --dry-run must report
    the same set of actions on the same input.

    Regression guard: this PR has already fixed six plan/apply divergences.
    Any new divergence must be caught here before it reaches production.

    Invariant: plan items and sync dry_run created/reconciled counts agree.
    """

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_plan_and_sync_dry_run_agree_on_reconcile(self, mock_norm, mock_load):
        """For an action-change case, plan --reconcile and sync --dry-run reconcile=1 both."""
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
        }
        client = _make_client(list_filters=[live_rule])

        plan_payload = _plan_payload(client, reconcile=True)
        plan_env = OutlookRulesPlanProcessor().process(plan_payload)

        sync_payload = _sync_payload(client, reconcile=True, dry_run=True)
        sync_env = OutlookRulesSyncProcessor().process(sync_payload)

        # Both agree: no creates, exactly one reconcile
        self.assertEqual(plan_env.payload.would_create, 0)
        self.assertEqual(plan_env.payload.would_reconcile, 1)
        self.assertEqual(sync_env.payload.created, 0)
        self.assertEqual(sync_env.payload.reconciled, 1)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_plan_and_sync_dry_run_agree_on_create(self, mock_norm, mock_load):
        """For a genuinely new rule, plan and sync dry_run agree on create=1, reconcile=0."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "brand-new@example.com"},
                "action": {"forward": "x@other.com"},
            },
        ]
        client = _make_client(list_filters=[])  # no live rules

        plan_payload = _plan_payload(client, reconcile=True)
        plan_env = OutlookRulesPlanProcessor().process(plan_payload)

        sync_payload = _sync_payload(client, reconcile=True, dry_run=True)
        sync_env = OutlookRulesSyncProcessor().process(sync_payload)

        self.assertEqual(plan_env.payload.would_create, 1)
        self.assertEqual(plan_env.payload.would_reconcile, 0)
        self.assertEqual(sync_env.payload.created, 1)
        self.assertEqual(sync_env.payload.reconciled, 0)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_plan_and_sync_dry_run_agree_on_case_only_noop(self, mock_norm, mock_load):
        """A rule differing only in criteria CASE is a no-op in both plan and sync.

        The third parity row, and the one tied to the data-loss regression: a live
        rule that already satisfies the desired spec, where only the criteria
        casing differs.  Both surfaces must report nothing to do -- if plan and
        sync disagree here, one of them is about to churn or destroy a rule that
        is already correct.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "nintendo.net OR accounts.nintendo.com"},
                "action": {"forward": "games@other.com"},
            },
        ]
        live_rule = {
            "id": "rule-correct",
            "criteria": {"from": "NINTENDO.NET OR ACCOUNTS.NINTENDO.COM"},
            "action": {"forward": "games@other.com"},
        }
        client = _make_client(list_filters=[live_rule])

        plan_env = OutlookRulesPlanProcessor().process(_plan_payload(client, reconcile=True))
        sync_env = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, dry_run=True)
        )

        # Nothing to do on either surface.
        self.assertEqual(plan_env.payload.would_create, 0)
        self.assertEqual(plan_env.payload.would_reconcile, 0)
        self.assertEqual(plan_env.payload.plan_items, [])
        self.assertEqual(sync_env.payload.created, 0)
        self.assertEqual(sync_env.payload.reconciled, 0)
        self.assertEqual(sync_env.payload.failed, 0)
        # Both surfaces are read-only on this input.
        self.assertEqual(client.delete_filter.call_count, 0)
        self.assertEqual(client.create_filter.call_count, 0)


# ---------------------------------------------------------------------------
# SEQUENCE PRESERVATION
# ---------------------------------------------------------------------------


class TestDryRunNeverCreatesFolders(unittest.TestCase):
    """``rules.sync --dry-run`` must not mutate the mailbox -- including folders.

    Folder resolution is the trap: ``_build_rule_action``'s fallback is
    ``ensure_folder_path``, which CREATES missing folders via Graph, and it runs
    before the per-spec ``dry_run`` check. So a preview whose cached folder map
    missed an ``add`` destination created a folder -- no rule was created, but the
    mailbox changed. Raised in review on PR #359 and probed:

        dry run -> ensure_folder_path called with ('Lists/News',)

    Pre-existing rather than introduced by the reconcile work, and the same
    preview-mutates class this PR has fixed repeatedly (see the sweep path, where
    ``_resolve_destination_folder`` already made the map-only choice).

    ``RuleContext.dry_run`` now carries the flag to the resolver, which falls back
    to the cached map and then to the path itself. The returned value is not a
    Graph id, which is correct for a preview: it only has to be stable and truthy
    so the rule key matches what a live run would build, and nothing in the
    dry-run path sends it to Graph. The parity test below pins that.
    """

    DESIRED = [{"match": {"from": "news.example"}, "action": {"add": ["Lists/News"]}}]
    REAL_ID = "folder-real-id"

    def _client(self, folder_map):
        client = _make_client(
            list_filters=[],
            name_to_id={"Lists/News": "cat-news"},
            folder_path_map=dict(folder_map),
        )
        client.ensure_folder_path.return_value = self.REAL_ID
        return client

    def _run(self, dry_run, folder_map):
        client = self._client(folder_map)
        payload = OutlookRulesSyncPayload(
            client=client,
            config_path="/test.yaml",
            dry_run=dry_run,
            move_to_folders=True,
            delete_missing=False,
            reconcile=True,
        )
        with (
            patch("core.yamlio.load_config", return_value={"filters": []}),
            patch("mail.dsl.normalize_filters_for_outlook", return_value=list(self.DESIRED)),
        ):
            envelope = OutlookRulesSyncProcessor().process(payload)
        return envelope, client

    def test_dry_run_does_not_call_ensure_folder_path(self):
        """Cache miss under dry-run resolves map-only; no folder is created."""
        envelope, client = self._run(dry_run=True, folder_map={})

        self.assertEqual(
            client.ensure_folder_path.call_count,
            0,
            "a dry run called ensure_folder_path, which creates folders via Graph",
        )
        self.assertEqual(client.create_filter.call_count, 0)
        self.assertEqual(client.delete_filter.call_count, 0)
        # The preview is still useful -- it reports the rule it would create.
        self.assertEqual(envelope.payload.created, 1)

    def test_live_run_still_resolves_the_folder(self):
        """Contrast: the live path still creates/resolves the folder as before.

        Without this, the guard could regress into never resolving folders at all,
        which would silently stop moving mail.
        """
        _, client = self._run(dry_run=False, folder_map={})

        self.assertEqual(client.ensure_folder_path.call_count, 1)
        self.assertEqual(client.ensure_folder_path.call_args.args, ("Lists/News",))

    def test_dry_run_and_live_agree_on_counts(self):
        """The guard must not introduce a preview/apply divergence.

        Dry-run now keys on the cached id (or the path on a miss) while live keys
        on the Graph id. If those disagreed, `sync --dry-run` could promise a
        create the live run treats as a no-op.
        """
        for label, fmap in (("cached", {"Lists/News": self.REAL_ID}), ("miss", {})):
            with self.subTest(folder_map=label):
                dry, _ = self._run(dry_run=True, folder_map=fmap)
                live, _ = self._run(dry_run=False, folder_map=fmap)
                self.assertEqual(dry.payload.created, live.payload.created)
                self.assertEqual(dry.payload.reconciled, live.payload.reconciled)


if __name__ == "__main__":
    unittest.main()
