"""Outlook rules reconcile tests: failure modes."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from mail.outlook import processors_rules_plan, processors_rules_sync
from mail.outlook.processors_rules_helpers import _criteria_key
from mail.outlook.processors_rules_index import _build_reconcile_index
from mail.outlook.processors_rules_plan import OutlookRulesPlanProcessor
from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor
from tests.mail_tests.outlook.rules_reconcile_helpers import (
    _make_client,
    _sync_payload,
)


class _GraphOutage(Exception):
    """A non-auth Graph failure (e.g. 503), which triggers the cache fallback."""

    response = type("_Resp", (), {"status_code": 503})()


class TestDestructiveModesRefuseFallbackData(unittest.TestCase):
    """``--reconcile`` / ``--delete-missing`` must not act on rules we never read.

    ``_fetch_rules_with_provenance`` falls back to a cached snapshot when the live
    read fails, and to ``[]`` when even that fails -- and ``[]`` means "unknown",
    not "the mailbox has no rules". Both destructive flags decide what to DELETE
    by comparing desired rules against that list, so fallback data is actively
    dangerous. Raised in review on PR #359 and probed before fixing:

        total failure -> created=2, status=success, zero rules ever read
                         (a duplicate of every rule, beside live rules it cannot see)
        stale cache   -> delete_filter('OLD-ID-no-longer-exists')

    The block is deliberately narrow; the contrast tests below pin that.
    """

    DESIRED = [{"match": {"from": "a.example"}, "action": {"forward": "a@x.com"}}]

    @staticmethod
    def _client(mode):
        client = MagicMock()
        if mode == "empty":
            client.list_filters.side_effect = _GraphOutage()
        elif mode == "fallback":

            def lf(use_cache=False, ttl=600):
                if not use_cache:
                    raise _GraphOutage()
                return [
                    {
                        "id": "OLD-ID",
                        "criteria": {"from": "a.example"},
                        "action": {"forward": "stale@x.com"},
                    }
                ]

            client.list_filters.side_effect = lf
        else:
            client.list_filters.return_value = [
                {
                    "id": "live-1",
                    "criteria": {"from": "a.example"},
                    "action": {"forward": "old@x.com"},
                }
            ]
        client.get_label_id_map.return_value = {}
        client.get_folder_path_map.return_value = {}
        return client

    def _run(self, mode, **flags):
        client = self._client(mode)
        with (
            patch("core.yamlio.load_config", return_value={"filters": []}),
            patch("mail.dsl.normalize_filters_for_outlook", return_value=list(self.DESIRED)),
        ):
            envelope = OutlookRulesSyncProcessor().process(_sync_payload(client, **flags))
        return envelope, client

    def test_reconcile_refused_when_rules_unreadable(self):
        """Total fetch failure: reconcile refuses rather than duplicating everything."""
        envelope, client = self._run("empty", reconcile=True, dry_run=False)

        self.assertEqual(envelope.status, "error")
        self.assertEqual(client.create_filter.call_count, 0)
        self.assertEqual(client.delete_filter.call_count, 0)
        self.assertIn("--reconcile", (envelope.diagnostics or {}).get("error", ""))

    def test_reconcile_refused_on_cached_snapshot(self):
        """Stale cache: reconcile refuses rather than deleting against stale IDs."""
        envelope, client = self._run("fallback", reconcile=True, dry_run=False)

        self.assertEqual(envelope.status, "error")
        self.assertEqual(client.delete_filter.call_count, 0)

    def test_delete_missing_refused_on_cached_snapshot(self):
        """--delete-missing is destructive on its own and is refused too."""
        envelope, client = self._run("fallback", delete_missing=True, dry_run=False)

        self.assertEqual(envelope.status, "error")
        self.assertEqual(client.delete_filter.call_count, 0)
        self.assertIn("--delete-missing", (envelope.diagnostics or {}).get("error", ""))

    def test_plain_sync_still_runs_on_fallback_data(self):
        """Contrast: plain sync is NOT blocked.

        It only creates missing rules, so stale data costs a duplicate rather than
        a deletion. Blocking it would make a transient Graph error break the common
        path -- a cure worse than the disease.
        """
        envelope, client = self._run("fallback", dry_run=False)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(client.create_filter.call_count, 1)

    def test_live_read_is_not_blocked(self):
        """Contrast: a successful live read reconciles normally.

        Without this, the guard could regress into refusing every reconcile.
        """
        envelope, _ = self._run("live", reconcile=True, delete_missing=True, dry_run=False)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.reconciled, 1)

    def test_auth_failure_still_propagates_as_auth_error(self):
        """A 401/403 is not fallback territory -- it keeps its own diagnostic."""
        client = MagicMock()
        resp = type("_R", (), {"status_code": 401})()
        exc = Exception("unauthorized")
        exc.response = resp
        client.list_filters.side_effect = exc
        client.get_label_id_map.return_value = {}
        client.get_folder_path_map.return_value = {}

        with (
            patch("core.yamlio.load_config", return_value={"filters": []}),
            patch("mail.dsl.normalize_filters_for_outlook", return_value=list(self.DESIRED)),
        ):
            envelope = OutlookRulesSyncProcessor().process(
                _sync_payload(client, reconcile=True, dry_run=False)
            )

        self.assertEqual(envelope.status, "error")
        self.assertIn("Auth failed", (envelope.diagnostics or {}).get("error", ""))

    def test_provenance_helper_reports_each_source(self):
        """Unit-level: the three provenance values every caller branches on."""
        from mail.outlook.processors_rules_helpers import _fetch_rules_with_provenance

        live = MagicMock()
        live.list_filters.return_value = [{"id": "x"}]
        self.assertEqual(_fetch_rules_with_provenance(live)[1], "live")

        empty = MagicMock()
        empty.list_filters.side_effect = _GraphOutage()
        rules, source = _fetch_rules_with_provenance(empty)
        self.assertEqual((rules, source), ([], "empty"))

        fb = MagicMock()

        def lf(use_cache=False, ttl=600):
            if not use_cache:
                raise _GraphOutage()
            return [{"id": "cached"}]

        fb.list_filters.side_effect = lf
        self.assertEqual(_fetch_rules_with_provenance(fb)[1], "fallback")


class TestReconcileFailureExitCode(unittest.TestCase):
    """A reconcile failure must not exit 0.

    ``run_pipeline`` (core/pipeline.py) computes the process exit code as
    ``0 if envelope.ok() else diagnostics["code"]``.  The sync processor used to
    return ``status="success"`` regardless of ``failed``, so a ``create_failed``
    -- a rule deleted with its replacement never created -- exited 0, identical
    to a clean run.  A cron job or workflow step saw success while a filter had
    silently disappeared; the only signal was a ``Failed: N`` line in
    human-readable text that nothing parses.

    Raised in review on PR #359.  These tests assert the EXIT CODE expression
    itself, not just the status field, because the status is one step removed
    from the thing that actually matters to a caller.
    """

    LIVE = [
        {
            "id": "bank-rule",
            "criteria": {"from": "bank.example"},
            "action": {"forward": "old@other.com"},
        }
    ]
    DESIRED = [
        {
            "match": {"from": "bank.example"},
            "action": {"forward": "new@other.com"},
        }
    ]

    @staticmethod
    def _exit_code(envelope):
        """Mirror run_pipeline's exit-code expression (core/pipeline.py)."""
        if envelope.ok():
            return 0
        return int((envelope.diagnostics or {}).get("code", 2))

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_create_failed_exits_nonzero(self, mock_norm, mock_load):
        """A lost rule exits nonzero, and the tally survives for recovery."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = list(self.DESIRED)
        client = _make_client(list_filters=[dict(r) for r in self.LIVE])
        client.create_filter.side_effect = Exception("graph 500")

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, dry_run=False)
        )

        self.assertNotEqual(
            self._exit_code(envelope),
            0,
            "a reconcile that lost a rule exited 0, indistinguishable from success",
        )
        self.assertEqual(envelope.payload.failed, 1)
        # The counts ARE the recovery information; a bare error would discard them.
        self.assertIsNotNone(envelope.payload)
        diag = envelope.diagnostics or {}
        self.assertTrue(diag.get("hint"), "a failure the user must act on needs a hint")

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_successful_reconcile_exits_zero(self, mock_norm, mock_load):
        """Contrast: a clean reconcile still exits 0.

        Without this, making failures exit nonzero could regress into making
        every reconcile exit nonzero, which no caller would tolerate.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = list(self.DESIRED)
        client = _make_client(list_filters=[dict(r) for r in self.LIVE])

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, dry_run=False)
        )

        self.assertEqual(self._exit_code(envelope), 0)
        self.assertEqual(envelope.payload.reconciled, 1)
        self.assertEqual(envelope.payload.failed, 0)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_fresh_create_failure_counts_as_failed_under_reconcile(self, mock_norm, mock_load):
        """A NEW rule whose create raises is `failed`, not `created`, under reconcile.

        Raised in review: the reconcile delete+create path reported its failures,
        but the fresh-create fallthrough still swallowed the exception and returned
        ``was_created=True``. So a brand-new rule whose create failed printed
        ``Created: 1`` and exited 0 while the rule did not exist -- the same silent
        loss, one branch over.

        A user who opted into a mode that tracks failures should see this one too.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "brand-new@example.com"},
                "action": {"forward": "x@other.com"},
            }
        ]
        client = _make_client(list_filters=[])  # no live rules: fresh-create path
        client.create_filter.side_effect = Exception("graph 500")

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=True, dry_run=False)
        )

        self.assertEqual(envelope.payload.failed, 1)
        self.assertEqual(
            envelope.payload.created,
            0,
            "a rule that was never created was counted as created",
        )
        self.assertNotEqual(self._exit_code(envelope), 0)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_non_reconcile_create_failure_still_exits_zero(self, mock_norm, mock_load):
        """The non-reconcile path is unchanged: a swallowed create still exits 0.

        Deliberate scope limit. On the default path a create failure has always
        been swallowed and counted as created, and changing that is a separate
        behavioural decision from fixing reconcile's lost-rule case.
        """
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {
                "match": {"from": "brand-new@example.com"},
                "action": {"forward": "x@other.com"},
            }
        ]
        client = _make_client(list_filters=[])
        client.create_filter.side_effect = Exception("graph 500")

        envelope = OutlookRulesSyncProcessor().process(
            _sync_payload(client, reconcile=False, dry_run=False)
        )

        self.assertEqual(self._exit_code(envelope), 0)
        self.assertEqual(envelope.payload.failed, 0)


class TestSharedReconcileIndex(unittest.TestCase):
    """Plan and sync build their reconcile index from ONE function.

    Plan used to carry its own copy that did not skip unmappable rules. Parity
    held only because both paths consult the unmappable index first -- a
    second copy of index logic is exactly how preview and apply drift apart.
    """

    UNMAPPABLE = {
        "id": "unmappable",
        "criteria": {"from": "bank.example"},
        "action": {"forward": "old@other.com"},
        "unmappedConditions": ["bodyContains"],
    }
    SIBLING = {
        "id": "sibling",
        "criteria": {"from": "bank.example"},
        "action": {"forward": "other@other.com"},
        "unmappedConditions": [],
    }

    def test_plan_and_sync_use_the_same_builder(self):
        self.assertIs(processors_rules_plan._build_reconcile_index, _build_reconcile_index)
        self.assertIs(processors_rules_sync._build_reconcile_index, _build_reconcile_index)
        self.assertFalse(hasattr(OutlookRulesPlanProcessor, "_build_reconcile_index"))
        self.assertFalse(hasattr(OutlookRulesSyncProcessor, "_build_reconcile_index"))

    def test_unmappable_rule_never_enters_the_index(self):
        """Listed first, the unmappable rule must not shadow its mappable sibling."""
        index = _build_reconcile_index({"u": dict(self.UNMAPPABLE), "s": dict(self.SIBLING)})
        key = _criteria_key({"from": "bank.example"})
        self.assertEqual(index[key]["id"], "sibling")

    def test_index_is_empty_when_only_unmappable_rules_exist(self):
        self.assertEqual(_build_reconcile_index({"u": dict(self.UNMAPPABLE)}), {})


if __name__ == "__main__":
    unittest.main()
