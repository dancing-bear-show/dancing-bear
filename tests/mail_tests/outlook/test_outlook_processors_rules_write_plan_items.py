"""Outlook rules write-path tests: plan items."""

from __future__ import annotations

import unittest
from typing import cast
from unittest.mock import MagicMock, patch

from mail.outlook.consumers import OutlookRulesPlanPayload
from mail.outlook.processors_rules_helpers import (
    RuleContext,
    _build_plan_action,
    _build_rule_action,
    _build_rule_criteria,
    _create_rule_key,
    _format_plan_action,
)
from mail.outlook.processors_rules_plan import OutlookRulesPlanProcessor, OutlookRulesPlanResult
from tests.mail_tests.outlook.rules_write_helpers import _make_client

# ---------------------------------------------------------------------------
# OutlookRulesPlanProcessor._build_plan_items
# ---------------------------------------------------------------------------


class TestBuildPlanItemsSkipNoCriteria(unittest.TestCase):
    """Line 242 / branch 241->242: continue when criteria is empty."""

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_spec_with_no_criteria_skipped(self, mock_norm, mock_load):
        """A spec with no valid match fields is skipped in plan output."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {}, "action": {}},  # empty — skipped
            {"match": {"from": "ok@example.com"}, "action": {"forward": "x@example.com"}},  # valid
        ]

        client = _make_client(list_filters=[])
        payload = OutlookRulesPlanPayload(client=client, config_path="/t.yaml")
        envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.would_create, 1)


class TestBuildPlanItemsSkipExisting(unittest.TestCase):
    """Branch 247->237: when computed key is already in existing_keys, skip."""

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_existing_key_not_included_in_plan(self, mock_norm, mock_load):
        """A desired spec whose key matches an existing rule is not in plan items."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [{"match": {"from": "old@example.com"}, "action": {}}]

        # Existing rule with the same from address — keys will collide
        existing_rule = {
            "criteria": {"from": "old@example.com"},
            "action": {},
        }
        client = _make_client(list_filters=[existing_rule])
        payload = OutlookRulesPlanPayload(client=client, config_path="/t.yaml")
        envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.would_create, 0)
        self.assertEqual(envelope.payload.plan_items, [])


class TestPlanProcessorHonoursNoMoveToFolder(unittest.TestCase):
    """The plan processor must not derive a folder for a keepInInbox rule.

    This exercises OutlookRulesPlanProcessor.process end to end (config load ->
    normalize -> _build_plan_action) rather than calling the action builder
    directly. That distinction is the whole point of these tests: the builder
    was already guarded, but `process` re-normalizes the derived config first,
    and normalization dropped the `noMoveToFolder` marker because it builds its
    action dict from an allowlist. The guard then never fired and the rule got
    a folder move anyway -- the exact inbox-move keepInInbox exists to prevent.

    Reproduced against live Outlook before the fix: `rules.plan` emitted
    `action={'moveToFolderId': 'Tech-Grafana', ...}` for the grafana rule.
    """

    def _plan(self, filters: list[dict]) -> list[str]:
        # Path-keyed: that is what the processor loads, and the ids are
        # deliberately unlike the normalized label spellings so an assertion can
        # tell a real resolution from the path-fallback string.
        client = _make_client(
            name_to_id={"Tech/Grafana": "cat-graf", "Lists/Commercial": "cat-comm"},
            folder_path_map={"Tech/Grafana": "folder-graf", "Lists/Commercial": "folder-comm"},
        )
        payload = OutlookRulesPlanPayload(
            client=client,
            config_path="/t.yaml",
            move_to_folders=True,
        )
        with patch("core.yamlio.load_config", return_value={"filters": filters}):
            envelope = OutlookRulesPlanProcessor().process(payload)
        self.assertEqual(envelope.status, "success")
        result = envelope.payload
        self.assertIsNotNone(result)
        # cast rather than `assert` for the Optional narrowing: bandit flags a
        # bare assert (B101) since it vanishes under -O. assertIsNotNone above
        # is the real check.
        return cast(OutlookRulesPlanResult, result).plan_items

    def test_keep_in_inbox_rule_plans_no_folder_move(self):
        """A derived noMoveToFolder rule must plan an action with no moveToFolderId."""
        items = self._plan(
            [
                {
                    "match": {"from": "grafana.com"},
                    "action": {"add": ["Tech/Grafana"], "noMoveToFolder": True},
                }
            ]
        )
        self.assertEqual(1, len(items))
        self.assertNotIn("moveToFolderId", items[0])

    def test_normal_rule_still_plans_a_folder_move(self):
        """Contrast: without the marker the folder derivation must still happen.

        Guards against "fixing" the bug by disabling folder moves for everyone,
        which would stop commercial and newsletter mail being filed.
        """
        items = self._plan(
            [{"match": {"from": "shop.example.com"}, "action": {"add": ["Lists/Commercial"]}}]
        )
        self.assertEqual(1, len(items))
        # The REAL id, not merely "some id". Asserting presence alone passed on
        # the path-fallback string `Lists-Commercial`, which is what made the
        # plan key diverge from apply's for every nested rule.
        self.assertIn("'moveToFolderId': 'folder-comm'", items[0])
        self.assertNotIn("Lists-Commercial", items[0])

    def test_raw_keep_in_inbox_config_plans_no_folder_move(self):
        """The RAW unified config must work too, with no derive step in between.

        Regression: `rules.plan`/`rules.sync`/`rules.sweep` accept the documented
        unified config directly, where the marker is still spelled `keepInInbox`.
        The fix originally keyed only on the derived `noMoveToFolder`, so this
        path kept deriving a folder from add[0] and moving the mail out.

        Verified live before the fix: `rules.plan` on a raw config emitted
        `action={'moveToFolderId': 'Tech-Grafana', ...}`.
        """
        items = self._plan(
            [
                {
                    "match": {"from": "grafana.com"},
                    "action": {"add": ["Tech/Grafana"], "keepInInbox": True},
                }
            ]
        )
        self.assertEqual(1, len(items))
        self.assertNotIn("moveToFolderId", items[0])

    def test_explicit_move_to_folder_wins_over_the_marker(self):
        """An explicit moveToFolder beats noMoveToFolder, and plan must agree with apply.

        The two co-occur in real output: `derive.filters
        --outlook-archive-on-remove-inbox` emits `moveToFolder: Archive`
        alongside the marker for any rule that removes INBOX.

        Regression: `_build_plan_action` did not check `moveToFolder` at all, so
        it reported no move while `_build_rule_action` (sync) and
        `_resolve_destination_folder` (sweep) both moved to Archive. A plan that
        contradicts its own apply is worse than either behaviour alone, because
        the plan is what you read before committing to the change.
        """
        items = self._plan(
            [
                {
                    "match": {"from": "grafana.com"},
                    "action": {"moveToFolder": "Archive", "noMoveToFolder": True},
                }
            ]
        )
        self.assertEqual(1, len(items))
        self.assertIn("moveToFolderId", items[0])

    def test_mixed_rules_each_take_their_own_path(self):
        """Both rule kinds in one config: only the marked one skips the move."""
        items = self._plan(
            [
                {
                    "match": {"from": "grafana.com"},
                    "action": {"add": ["Tech/Grafana"], "noMoveToFolder": True},
                },
                {"match": {"from": "shop.example.com"}, "action": {"add": ["Lists/Commercial"]}},
            ]
        )
        self.assertEqual(2, len(items))
        graf = next(i for i in items if "grafana.com" in i)
        comm = next(i for i in items if "shop.example.com" in i)
        self.assertNotIn("moveToFolderId", graf)
        self.assertIn("moveToFolderId", comm)


class TestPlanNestedExplicitDestination(unittest.TestCase):
    """A nested explicit `moveToFolder` must key and display the same as sync.

    Regression: `_build_plan_action` normalized the path before looking it up,
    turning `Security/Alerts` into `Security-Alerts`. That matched no key in
    either folder map, so the normalized string was used AS the folder id —
    while sync resolved the real path through `ensure_folder_path()` and got a
    Graph id. The plan's `_create_rule_key` therefore differed from apply's, so
    an existing rule was reported as "Would create" and the destination was
    displayed with the wrong name.

    Two changes are needed together: look the raw path up first, and give plan
    a path-keyed map (`get_folder_path_map`, as sync and sweep already use)
    rather than `get_folder_id_map`, which keys displayName only and can never
    contain a nested path.
    """

    ACTION = {"add": ["Security/Alerts"], "moveToFolder": "Security/Alerts"}
    MATCH = {"from": "sec.example.net"}
    PATH_MAP = {"Security/Alerts": "real-graph-id"}

    def test_plan_key_matches_sync_key(self):
        """The same spec must produce the same rule key in plan and sync."""
        plan_ctx = RuleContext.for_plan(
            name_to_id={"Security/Alerts": "cat-sec"},
            folder_map=self.PATH_MAP,
            move_to_folders=True,
        )
        client = MagicMock()
        client.ensure_folder_path.return_value = "real-graph-id"
        sync_ctx = RuleContext(
            client=client,
            name_to_id={"Security/Alerts": "cat-sec"},
            folder_map=self.PATH_MAP,
            move_to_folders=True,
        )

        plan_action = _build_plan_action(dict(self.ACTION), plan_ctx)
        sync_action = _build_rule_action(dict(self.ACTION), sync_ctx)

        self.assertEqual("real-graph-id", plan_action["moveToFolderId"])
        self.assertEqual(sync_action, plan_action)
        crit = _build_rule_criteria(self.MATCH)
        self.assertEqual(
            _create_rule_key(crit, sync_action),
            _create_rule_key(crit, plan_action),
            "plan key must match sync key or plan reports an existing rule as new",
        )

    def test_plan_displays_the_real_path(self):
        """Display resolves back to `Security/Alerts`, not `Security-Alerts`."""
        plan_ctx = RuleContext.for_plan(
            name_to_id={}, folder_map=self.PATH_MAP, move_to_folders=True
        )
        action = _build_plan_action(dict(self.ACTION), plan_ctx)
        disp = _format_plan_action(action, self.PATH_MAP)
        self.assertEqual("Security/Alerts", disp["moveToFolder"])

    def test_nested_raw_add_label_resolves_to_the_real_id(self):
        """A nested label in `add[]` must resolve like sync, not to its alias.

        Regression: the `add[0]` branch normalized before the lookup, so a raw
        `add: [Lists/Commercial]` became `Lists-Commercial`, missed the
        path-keyed map, and was used as the folder id — while
        `_build_rule_action` resolves the raw path and gets a Graph id. Keys
        then diverged for every nested raw rule, not just explicit ones.
        """
        path_map = {"Lists/Commercial": "real-comm-id"}
        plan_ctx = RuleContext.for_plan(name_to_id={}, folder_map=path_map, move_to_folders=True)
        client = MagicMock()
        client.ensure_folder_path.return_value = "real-comm-id"
        sync_ctx = RuleContext(
            client=client, name_to_id={}, folder_map=path_map, move_to_folders=True
        )

        spec = {"add": ["Lists/Commercial"]}
        plan_action = _build_plan_action(dict(spec), plan_ctx)
        sync_action = _build_rule_action(dict(spec), sync_ctx)

        self.assertEqual("real-comm-id", plan_action["moveToFolderId"])
        self.assertEqual(sync_action, plan_action)
        crit = _build_rule_criteria({"from": "shop.example.com"})
        self.assertEqual(_create_rule_key(crit, sync_action), _create_rule_key(crit, plan_action))

    def test_explicit_destination_loads_path_map_under_categories_only(self):
        """`--categories-only` must still resolve an explicit destination.

        Regression: the map was gated on `move_to_folders` alone, but both
        builders honour an explicit `moveToFolder` regardless of that flag. With
        `--categories-only` the plan therefore fell back to the literal path
        while apply used the Graph id, so an existing rule read as "Would
        create".
        """
        client = _make_client(folder_path_map={"Security/Alerts": "real-sec-id"})
        payload = OutlookRulesPlanPayload(
            client=client, config_path="/t.yaml", move_to_folders=False
        )
        filters = [
            {
                "match": {"from": "sec.example.net"},
                "action": {"add": ["Security/Alerts"], "moveToFolder": "Security/Alerts"},
            }
        ]
        with patch("core.yamlio.load_config", return_value={"filters": filters}):
            envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        result = envelope.payload
        self.assertIsNotNone(result)
        items = cast(OutlookRulesPlanResult, result).plan_items
        self.assertEqual(1, len(items))
        self.assertIn("'moveToFolderId': 'real-sec-id'", items[0])
        client.get_folder_path_map.assert_called_once()

    def test_no_explicit_destination_skips_the_map_under_categories_only(self):
        """Contrast: with nothing to resolve, the map must not be fetched.

        Keeps the fix above from turning into an unconditional extra API call on
        every categories-only plan.
        """
        client = _make_client(folder_path_map={"Security/Alerts": "real-sec-id"})
        payload = OutlookRulesPlanPayload(
            client=client, config_path="/t.yaml", move_to_folders=False
        )
        filters = [
            {
                "match": {"from": "a@example.com"},
                "action": {"add": ["Tech/Grafana"], "noMoveToFolder": True},
            }
        ]
        with patch("core.yamlio.load_config", return_value={"filters": filters}):
            envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        client.get_folder_path_map.assert_not_called()

    def test_plan_folder_map_matches_syncs_cache_policy(self):
        """The plan must resolve folders the same way the apply will.

        Sync calls `get_folder_path_map()` with its 600s default and has no
        `use_cache` field, and `_build_rule_action` consults that cached map
        before falling back to `ensure_folder_path`
        (processors_rules_helpers.py:86). Sync is therefore cache-backed, so a
        plan reading *fresher* folders than sync would disagree with the apply
        it previews — the opposite of what a preview is for.

        Two earlier attempts got this wrong. Passing `ttl=1` to force freshness
        left a sub-second race and diverged from sync the rest of the time.
        Passing `payload.cache_ttl` then let `rules.plan --cache-ttl 1` read a
        fresher map than the apply — and those flags are about the *rules*
        fetch, not folders; `rules.sync` has no cache flags at all.

        So the call takes NO cache arguments: identical to sync's. Verified
        against core/cache.py that no clean per-key bypass exists either —
        `ttl=0` and any negative ttl skip the `ttl > 0` guard and serve an entry
        of any age, and `clear_cache=True` rmtree's the whole provider cache
        directory including the rules cache used here as an outage fallback.

        `cache_ttl` is varied across subtests precisely to prove it does NOT
        reach this call.
        """
        for use_cache, cache_ttl in ((False, 600), (True, 600), (False, 1)):
            with self.subTest(use_cache=use_cache, cache_ttl=cache_ttl):
                client = _make_client(folder_path_map={"Security/Alerts": "real-sec-id"})
                payload = OutlookRulesPlanPayload(
                    client=client,
                    config_path="/t.yaml",
                    move_to_folders=True,
                    use_cache=use_cache,
                    cache_ttl=cache_ttl,
                )
                filters = [
                    {
                        "match": {"from": "sec.example.net"},
                        "action": {"add": ["Security/Alerts"], "moveToFolder": "Security/Alerts"},
                    }
                ]
                with patch("core.yamlio.load_config", return_value={"filters": filters}):
                    envelope = OutlookRulesPlanProcessor().process(payload)

                self.assertEqual(envelope.status, "success")
                call = client.get_folder_path_map.call_args
                self.assertEqual((), call.args, "no positional cache args")
                self.assertEqual({}, call.kwargs, "must call exactly as sync does")

    def test_plan_processor_requests_a_path_keyed_map(self):
        """The processor must source folder ids by path, as sync and sweep do.

        Asserted at the client-call level: with only `get_folder_id_map`
        populated (displayName keys), a nested destination cannot resolve.
        """
        client = _make_client(folder_path_map=self.PATH_MAP)
        client.get_folder_id_map.return_value = {"Alerts": "wrong-id"}
        payload = OutlookRulesPlanPayload(
            client=client, config_path="/t.yaml", move_to_folders=True
        )
        with patch(
            "core.yamlio.load_config",
            return_value={"filters": [{"match": self.MATCH, "action": dict(self.ACTION)}]},
        ):
            envelope = OutlookRulesPlanProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        client.get_folder_path_map.assert_called_once()
        client.get_folder_id_map.assert_not_called()


if __name__ == "__main__":
    unittest.main()
