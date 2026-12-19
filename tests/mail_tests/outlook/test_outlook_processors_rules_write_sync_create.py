"""Outlook rules write-path tests: sync create."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, patch

from mail.outlook.consumers import OutlookRulesPlanPayload, OutlookRulesSyncPayload
from mail.outlook.processors_rules_plan import OutlookRulesPlanProcessor, OutlookRulesPlanResult
from mail.outlook.processors_rules_sync import OutlookRulesSyncProcessor, OutlookRulesSyncResult
from tests.mail_tests.outlook.rules_write_helpers import (
    _make_client,
    _make_ctx,
)

# ---------------------------------------------------------------------------
# OutlookRulesSyncProcessor._create_rule_if_new
# ---------------------------------------------------------------------------


class TestCreateRuleIfNewNoCriteria(unittest.TestCase):
    """Line 121 / branch 120->121: empty criteria returns None."""

    def test_empty_match_returns_none(self):
        """A spec with no recognised match keys yields None (not a tuple)."""
        proc = OutlookRulesSyncProcessor()
        ctx = _make_ctx()
        result = proc._create_rule_if_new(
            spec={"match": {}, "action": {}},
            existing={},
            ctx=ctx,
            dry_run=True,
        )
        self.assertIsNone(result)

    def test_missing_match_key_returns_none(self):
        """A spec with no 'match' key at all also returns None."""
        proc = OutlookRulesSyncProcessor()
        ctx = _make_ctx()
        result = proc._create_rule_if_new(
            spec={"action": {"add": ["Label1"]}},
            existing={},
            ctx=ctx,
            dry_run=True,
        )
        self.assertIsNone(result)


class TestCreateRuleIfNewAlreadyExists(unittest.TestCase):
    """Line 126 / branch 125->126: key already in existing returns (key, False)."""

    def test_existing_key_returns_false_created(self):
        """When the computed key is already in existing, was_created is False."""
        proc = OutlookRulesSyncProcessor()
        ctx = _make_ctx(name_to_id={"Work": "cat-work"})

        spec = {"match": {"from": "boss@example.com"}, "action": {"add": ["Work"]}}

        # First run with empty existing to learn the key
        result_new = proc._create_rule_if_new(spec, {}, ctx, dry_run=True)
        self.assertIsNotNone(result_new)
        key, was_created, _, _was_failed, _ = result_new
        self.assertTrue(was_created)

        # Now run again with that key pre-populated in existing
        existing = {key: {"id": "rule-existing"}}
        result_dup = proc._create_rule_if_new(spec, existing, ctx, dry_run=True)
        self.assertIsNotNone(result_dup)
        returned_key, was_created_dup, _, _was_failed_dup, _ = result_dup
        self.assertEqual(returned_key, key)
        self.assertFalse(was_created_dup)


class TestCreateRuleIfNewApplyPath(unittest.TestCase):
    """Lines 129-132 / branch 128->129: dry_run=False calls create_filter."""

    def test_dry_run_false_calls_create_filter(self):
        """When dry_run is False and key is new, create_filter is called."""
        mock_client = MagicMock()
        ctx = _make_ctx(client=mock_client)

        proc = OutlookRulesSyncProcessor()
        result = proc._create_rule_if_new(
            spec={"match": {"from": "news@example.com"}, "action": {"forward": "x@example.com"}},
            existing={},
            ctx=ctx,
            dry_run=False,
        )
        self.assertIsNotNone(result)
        _key, was_created, _, _was_failed, _ = result
        self.assertTrue(was_created)
        mock_client.create_filter.assert_called_once()

    def test_non_reconcile_create_failure_still_counts_as_created(self):
        """On the NON-reconcile path a create exception is swallowed, by design.

        Named for the path it covers. The old name
        (`test_create_filter_exception_is_swallowed`) read as a general contract,
        which is now wrong: under `--reconcile` a create failure is counted as
        `failed`, never `created`, because there it can mean a rule was deleted
        and not replaced. Here `reconcile_index` is None, nothing was deleted
        first, and a transient create failure leaves the mailbox as it was — so
        counting it as attempted is the long-standing behaviour and must not
        change.

        `was_failed` is asserted False explicitly so the two paths stay visibly
        distinct, and so adding a `reconcile_index=` here without updating the
        assertion fails loudly instead of quietly widening the swallow.
        """
        mock_client = MagicMock()
        mock_client.create_filter.side_effect = Exception("Graph API 429")
        ctx = _make_ctx(client=mock_client)

        proc = OutlookRulesSyncProcessor()
        result = proc._create_rule_if_new(
            spec={"match": {"from": "spam@example.com"}, "action": {"forward": "x@example.com"}},
            existing={},
            ctx=ctx,
            dry_run=False,
        )
        self.assertIsNotNone(result)
        _key, was_created, _was_reconciled, was_failed, _ = result
        self.assertTrue(was_created)
        self.assertFalse(was_failed, "non-reconcile path must not set the failed flag")
        mock_client.create_filter.assert_called_once()


# ---------------------------------------------------------------------------
# OutlookRulesSyncProcessor._create_desired_rules
# ---------------------------------------------------------------------------


class TestCreateDesiredRulesSkipInvalid(unittest.TestCase):
    """Line 153 / branch 152->153: None result from _create_rule_if_new is skipped."""

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_invalid_spec_not_counted(self, mock_norm, mock_load):
        """A spec with no valid criteria contributes 0 to created count."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {}, "action": {}},  # invalid — no criteria
            {
                "match": {"from": "valid@example.com"},
                "action": {"forward": "x@example.com"},
            },  # valid
        ]

        client = _make_client(list_filters=[])
        payload = OutlookRulesSyncPayload(client=client, config_path="/t.yaml", dry_run=True)
        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        # Only the valid spec was created
        self.assertEqual(envelope.payload.created, 1)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_two_new_specs_both_counted(self, mock_norm, mock_load):
        """Two valid new specs both count as created; loop iterates twice with was_created=True."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "first@example.com"}, "action": {"forward": "x@example.com"}},
            {"match": {"from": "second@example.com"}, "action": {"forward": "y@example.com"}},
        ]

        client = _make_client(list_filters=[])
        payload = OutlookRulesSyncPayload(client=client, config_path="/t.yaml", dry_run=True)
        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.created, 2)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_existing_spec_not_counted(self, mock_norm, mock_load):
        """Branch 156->150: was_created=False when key already exists does not increment created."""
        mock_load.return_value = {"filters": []}
        # One desired spec
        mock_norm.return_value = [{"match": {"from": "repeat@example.com"}, "action": {}}]
        # The same rule exists already; compute canonical key via a quick helper run
        # We pre-seed existing by running process() dry once, then using the rule dict
        existing_rule = {
            "criteria": {"from": "repeat@example.com"},
            "action": {},
        }
        client = _make_client(list_filters=[existing_rule])
        payload = OutlookRulesSyncPayload(client=client, config_path="/t.yaml", dry_run=True)
        envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        # Rule already exists, so created == 0
        self.assertEqual(envelope.payload.created, 0)


class TestSyncNeverCreatesAnActionlessRule(unittest.TestCase):
    """Derive must not hand sync a spec that becomes `create_filter(crit, {})`.

    `create_filter` sets `stopProcessingRules: True` unconditionally
    (`core/outlook/_mail_labels.py:202`), so an empty action produces a rule
    that matches mail, does nothing, and halts every later inbox rule.

    This is the sync-side half of the derive fix: the derive test asserts the
    actionless spec is omitted, and this one asserts what would happen if it
    ever reached sync again.
    """

    def _derive(self, yaml_text: str, archive: bool) -> list[dict]:
        import tempfile

        import yaml as _yaml

        from mail.config_cli.pipeline_derive import (
            DeriveFiltersProcessor,
            DeriveFiltersRequest,
        )

        with tempfile.TemporaryDirectory() as td:
            ip = Path(td) / "in.yaml"
            ip.write_text(yaml_text)
            og, oo = Path(td) / "g.yaml", Path(td) / "o.yaml"
            res = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(ip),
                    out_gmail=str(og),
                    out_outlook=str(oo),
                    outlook_archive_on_remove_inbox=archive,
                )
            )
            self.assertTrue(res.ok(), "derive step failed")
            return _yaml.safe_load(oo.read_text())["filters"]

    ARCHIVE_ONLY = (
        "filters:\n"
        "  - match:\n"
        "      from: grafana.com\n"
        "    action:\n"
        "      keepInInbox: true\n"
        "      remove: [INBOX]\n"
    )

    def test_archive_only_keep_in_inbox_creates_no_rule(self):
        """End to end: derive omits it, so sync creates nothing."""
        specs = self._derive(self.ARCHIVE_ONLY, archive=True)
        client = _make_client()
        payload = OutlookRulesSyncPayload(
            client=client, config_path="/t.yaml", dry_run=False, move_to_folders=True
        )
        with patch("core.yamlio.load_config", return_value={"filters": specs}):
            envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        client.create_filter.assert_not_called()

    def test_sync_skips_an_empty_action_spec_from_any_source(self):
        """Sync guards the built action itself, not just derive's output.

        This started as documentation of the hazard — it asserted that an empty
        action DID reach `create_filter`, to explain why derive must not emit
        one. That was not enough: `rules.sync` also accepts the RAW unified
        config, where `_drop_actionless_specs` never runs, so a
        `keepInInbox` + `remove: [INBOX]` rule with no category arrived here
        intact and created the stop-processing no-op rule anyway.

        `_create_rule_if_new` now returns None on an empty built action, which
        covers both config shapes and anything else that empties an action on
        the way in. The spec contributes no key either, so `--delete-missing`
        does not treat a skipped spec as one to preserve.
        """
        client = _make_client()
        payload = OutlookRulesSyncPayload(
            client=client, config_path="/t.yaml", dry_run=False, move_to_folders=True
        )
        specs = [{"match": {"from": "grafana.com"}, "action": {}}]
        with patch("core.yamlio.load_config", return_value={"filters": specs}):
            envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        client.create_filter.assert_not_called()
        result = envelope.payload
        self.assertIsNotNone(result)
        self.assertEqual(0, cast(OutlookRulesSyncResult, result).created)

    def test_sync_skips_a_raw_archive_only_keep_in_inbox_rule(self):
        """The raw-config path, end to end: no rule created.

        Regression: derive drops the actionless spec, but `rules.sync --config`
        on the documented unified YAML skips derive entirely. Verified before
        the fix — this exact input produced `create_filter(criteria, {})`.
        """
        client = _make_client()
        payload = OutlookRulesSyncPayload(
            client=client, config_path="/t.yaml", dry_run=False, move_to_folders=True
        )
        raw = [
            {
                "match": {"from": "grafana.com"},
                "action": {"keepInInbox": True, "remove": ["INBOX"]},
            }
        ]
        with patch("core.yamlio.load_config", return_value={"filters": raw}):
            envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        client.create_filter.assert_not_called()

    def test_plan_does_not_predict_a_rule_sync_will_skip(self):
        """Plan must apply the same actionless guard sync does.

        Regression: the guard went into `_create_rule_if_new` (sync) only, so a
        raw `keepInInbox` + `remove: [INBOX]` config made plan emit
        `Would create ... action={}` while sync created nothing. A plan that
        predicts a rule the apply will not create is the same class of defect as
        a dry-run that under-reports — the preview disagreeing with the apply.

        Both routes to an empty action are covered: no category at all, and an
        `add` list that coerces to empty.
        """
        cases = {
            "no category": {"keepInInbox": True, "remove": ["INBOX"]},
            "add coerces to empty": {"add": ["", None], "keepInInbox": True},
        }
        for label, action in cases.items():
            with self.subTest(case=label):
                filters = [{"match": {"from": "grafana.com"}, "action": action}]

                plan_client = _make_client()
                plan_payload = OutlookRulesPlanPayload(
                    client=plan_client, config_path="/t.yaml", move_to_folders=True
                )
                with patch("core.yamlio.load_config", return_value={"filters": filters}):
                    plan_env = OutlookRulesPlanProcessor().process(plan_payload)

                sync_client = _make_client()
                sync_payload = OutlookRulesSyncPayload(
                    client=sync_client,
                    config_path="/t.yaml",
                    dry_run=False,
                    move_to_folders=True,
                )
                with patch("core.yamlio.load_config", return_value={"filters": filters}):
                    sync_env = OutlookRulesSyncProcessor().process(sync_payload)

                plan_result = plan_env.payload
                self.assertIsNotNone(plan_result)
                items = cast(OutlookRulesPlanResult, plan_result).plan_items
                self.assertEqual([], items, "plan must not predict a skipped rule")
                sync_client.create_filter.assert_not_called()
                sync_result = sync_env.payload
                self.assertIsNotNone(sync_result)
                self.assertEqual(0, cast(OutlookRulesSyncResult, sync_result).created)

    def test_sync_still_creates_a_rule_with_a_real_action(self):
        """Contrast: the guard must not suppress rules that do something."""
        client = _make_client(name_to_id={"Tech/Grafana": "cat-graf"})
        payload = OutlookRulesSyncPayload(
            client=client, config_path="/t.yaml", dry_run=False, move_to_folders=False
        )
        specs = [{"match": {"from": "grafana.com"}, "action": {"add": ["Tech/Grafana"]}}]
        with patch("core.yamlio.load_config", return_value={"filters": specs}):
            envelope = OutlookRulesSyncProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        client.create_filter.assert_called_once()
        _criteria, action = client.create_filter.call_args.args
        self.assertEqual(["cat-graf"], action["addLabelIds"])


if __name__ == "__main__":
    unittest.main()
