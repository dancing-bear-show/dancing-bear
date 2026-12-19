"""Outlook rules write-path tests: sweep."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, patch

from mail.outlook.consumers import OutlookRulesSweepPayload
from mail.outlook.processors_rules_sweep import OutlookRulesSweepProcessor, OutlookRulesSweepResult
from tests.mail_tests.outlook.rules_write_helpers import _make_client

# ---------------------------------------------------------------------------
# OutlookRulesSweepProcessor.process — exception path
# ---------------------------------------------------------------------------


class TestSweepProcessorException(unittest.TestCase):
    """Lines 293-294: outer exception handler in sweep process()."""

    @patch("core.yamlio.load_config")
    def test_config_error_returns_error_envelope(self, mock_load):
        """If load_config raises, process returns an error envelope."""
        mock_load.side_effect = Exception("YAML parse error")
        client = MagicMock()
        payload = OutlookRulesSweepPayload(client=client, config_path="/bad.yaml")
        envelope = OutlookRulesSweepProcessor().process(payload)

        self.assertEqual(envelope.status, "error")
        self.assertIsNone(envelope.payload)
        self.assertIn("YAML parse error", envelope.diagnostics["error"])
        self.assertEqual(envelope.diagnostics["code"], 1)


# ---------------------------------------------------------------------------
# OutlookRulesSweepProcessor._clear_cache_if_needed
# ---------------------------------------------------------------------------


class TestClearCacheIfNeeded(unittest.TestCase):
    """Lines 303-306 / branch 302->303."""

    def test_clear_cache_true_calls_cfg_clear(self):
        """clear_cache=True calls client.cfg_clear()."""
        mock_client = MagicMock()
        proc = OutlookRulesSweepProcessor()
        proc._clear_cache_if_needed(mock_client, clear_cache=True)
        mock_client.cfg_clear.assert_called_once()

    def test_clear_cache_false_does_not_call_cfg_clear(self):
        """clear_cache=False: cfg_clear never called."""
        mock_client = MagicMock()
        proc = OutlookRulesSweepProcessor()
        proc._clear_cache_if_needed(mock_client, clear_cache=False)
        mock_client.cfg_clear.assert_not_called()

    def test_cfg_clear_exception_is_swallowed(self):
        """If cfg_clear raises, the exception is silently absorbed."""
        mock_client = MagicMock()
        mock_client.cfg_clear.side_effect = Exception("Cache unavailable")
        proc = OutlookRulesSweepProcessor()
        # Should not raise
        proc._clear_cache_if_needed(mock_client, clear_cache=True)
        mock_client.cfg_clear.assert_called_once()


# ---------------------------------------------------------------------------
# OutlookRulesSweepProcessor._process_sweep_rules — skip branches
# ---------------------------------------------------------------------------


class TestProcessSweepRulesSkips(unittest.TestCase):
    """Lines 322, 328, 332 / branches 321->322, 327->328, 331->332."""

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_no_search_query_rule_skipped(self, mock_norm, mock_load):
        """A spec with no matchable search query (srch='') is skipped."""
        mock_load.return_value = {"filters": []}
        # A spec with no 'from' or 'subject' produces empty search query
        mock_norm.return_value = [{"match": {}, "action": {}}]

        client = MagicMock()
        client.get_folder_path_map.return_value = {}
        payload = OutlookRulesSweepPayload(
            client=client, config_path="/t.yaml", dry_run=True, move_to_folders=True
        )
        envelope = OutlookRulesSweepProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.moved, 0)
        client.search_inbox_messages.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_no_destination_folder_rule_skipped(self, mock_norm, mock_load):
        """A spec whose action has no valid folder destination is skipped."""
        mock_load.return_value = {"filters": []}
        # Has a search query but no moveToFolder and move_to_folders=False
        mock_norm.return_value = [{"match": {"from": "news@example.com"}, "action": {}}]

        client = MagicMock()
        client.get_folder_path_map.return_value = {}
        payload = OutlookRulesSweepPayload(
            client=client,
            config_path="/t.yaml",
            dry_run=True,
            move_to_folders=False,  # no automatic folder resolution
        )
        envelope = OutlookRulesSweepProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.moved, 0)
        client.search_inbox_messages.assert_not_called()

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_no_messages_found_rule_skipped(self, mock_norm, mock_load):
        """When search returns no messages, no move is attempted."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"moveToFolder": "Archive"}}
        ]

        client = MagicMock()
        client.get_folder_path_map.return_value = {"Archive": "folder-arch"}
        client.search_inbox_messages.return_value = []  # no messages
        payload = OutlookRulesSweepPayload(
            client=client, config_path="/t.yaml", dry_run=True, move_to_folders=True
        )
        envelope = OutlookRulesSweepProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.moved, 0)
        client.move_message.assert_not_called()


# ---------------------------------------------------------------------------
# OutlookRulesSweepProcessor._move_messages
# ---------------------------------------------------------------------------


class TestMoveMessages(unittest.TestCase):
    """Lines 364-371 / branches 361->364, 365->366, 365->371."""

    def test_dry_run_returns_count_without_moving(self):
        """dry_run=True: count is len(ids), move_message never called."""
        mock_client = MagicMock()
        proc = OutlookRulesSweepProcessor()
        moved = proc._move_messages(mock_client, ["m1", "m2", "m3"], "dest-id", dry_run=True)
        self.assertEqual(moved, 3)
        mock_client.move_message.assert_not_called()

    def test_apply_path_moves_all_messages(self):
        """dry_run=False: each id is moved, total count returned."""
        mock_client = MagicMock()
        mock_client.move_message.return_value = None
        proc = OutlookRulesSweepProcessor()
        moved = proc._move_messages(mock_client, ["m1", "m2"], "dest-id", dry_run=False)
        self.assertEqual(moved, 2)
        self.assertEqual(mock_client.move_message.call_count, 2)
        mock_client.move_message.assert_any_call("m1", "dest-id")
        mock_client.move_message.assert_any_call("m2", "dest-id")

    def test_move_message_exception_skips_message(self):
        """If move_message raises for one message, it is skipped; others still counted."""
        mock_client = MagicMock()
        # First call raises, second succeeds
        mock_client.move_message.side_effect = [Exception("Locked"), None]
        proc = OutlookRulesSweepProcessor()
        moved = proc._move_messages(mock_client, ["m-fail", "m-ok"], "dest-id", dry_run=False)
        self.assertEqual(moved, 1)
        self.assertEqual(mock_client.move_message.call_count, 2)

    def test_empty_message_list_returns_zero(self):
        """Empty ids list: no calls, moved=0."""
        mock_client = MagicMock()
        proc = OutlookRulesSweepProcessor()
        moved = proc._move_messages(mock_client, [], "dest-id", dry_run=False)
        self.assertEqual(moved, 0)
        mock_client.move_message.assert_not_called()


# ---------------------------------------------------------------------------
# Full sweep integration with clear_cache and non-dry-run
# ---------------------------------------------------------------------------


class TestSweepFullIntegration(unittest.TestCase):
    """Exercise clear_cache, actual message move, and count aggregation."""

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_sweep_with_clear_cache_and_real_moves(self, mock_norm, mock_load):
        """Sweep with clear_cache=True and dry_run=False moves messages."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "news@example.com"}, "action": {"moveToFolder": "Archive"}}
        ]

        client = MagicMock()
        client.cfg_clear.return_value = None
        client.get_folder_path_map.return_value = {"Archive": "folder-arch"}
        client.ensure_folder_path.return_value = "folder-arch"
        client.search_inbox_messages.return_value = ["m1", "m2"]
        client.move_message.return_value = None

        payload = OutlookRulesSweepPayload(
            client=client,
            config_path="/t.yaml",
            dry_run=False,
            move_to_folders=True,
            clear_cache=True,
        )
        envelope = OutlookRulesSweepProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.moved, 2)
        client.cfg_clear.assert_called_once()
        self.assertEqual(client.move_message.call_count, 2)

    @patch("core.yamlio.load_config")
    @patch("mail.dsl.normalize_filters_for_outlook")
    def test_sweep_multiple_rules_count_aggregated(self, mock_norm, mock_load):
        """moved count aggregates across multiple rules."""
        mock_load.return_value = {"filters": []}
        mock_norm.return_value = [
            {"match": {"from": "a@example.com"}, "action": {"moveToFolder": "FolderA"}},
            {"match": {"from": "b@example.com"}, "action": {"moveToFolder": "FolderB"}},
        ]

        client = MagicMock()
        client.get_folder_path_map.return_value = {
            "FolderA": "fid-a",
            "FolderB": "fid-b",
        }
        folder_map = {"FolderA": "fid-a", "FolderB": "fid-b"}
        client.ensure_folder_path.side_effect = lambda p: folder_map[p]
        client.search_inbox_messages.side_effect = [["m1", "m2"], ["m3"]]
        client.move_message.return_value = None

        payload = OutlookRulesSweepPayload(
            client=client,
            config_path="/t.yaml",
            dry_run=False,
            move_to_folders=True,
        )
        envelope = OutlookRulesSweepProcessor().process(payload)

        self.assertEqual(envelope.status, "success")
        self.assertEqual(envelope.payload.moved, 3)


class TestSweepHonoursKeepInInboxEndToEnd(unittest.TestCase):
    """Real derive output through the real sweep processor, NOT dry-run.

    The helper-level tests mock the action spec directly. This one derives it
    from a unified config, so it covers the derive->sweep seam where the marker
    could be lost or overridden, and asserts on `move_message` — the call that
    actually takes mail out of the inbox — rather than on a resolved folder ID.

    Non-dry-run on purpose: `_resolve_destination_folder` branches on `dry_run`,
    so a dry-run-only test leaves the live path unproven.
    """

    def _derive_outlook_action(self, yaml_text: str, archive: bool) -> dict:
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
                    outlook_move_to_folders=not archive,
                )
            )
            self.assertTrue(res.ok(), "derive step failed")
            doc = _yaml.safe_load(oo.read_text())
        return doc["filters"][0]

    def _sweep(self, spec: dict) -> MagicMock:
        client = _make_client(folder_path_map={"Tech/Grafana": "fid-graf", "Archive": "fid-arch"})
        client.ensure_folder_path.return_value = "fid-arch"
        client.search_inbox_messages.return_value = ["m1", "m2"]
        payload = OutlookRulesSweepPayload(
            client=client,
            config_path="/t.yaml",
            dry_run=False,
            move_to_folders=True,
        )
        with patch("core.yamlio.load_config", return_value={"filters": [spec]}):
            envelope = OutlookRulesSweepProcessor().process(payload)
        self.assertEqual(envelope.status, "success")
        return client

    KEEP_PLUS_REMOVE = (
        "filters:\n"
        "  - match:\n"
        "      from: grafana.com\n"
        "    action:\n"
        "      add: [Tech/Grafana]\n"
        "      keepInInbox: true\n"
        "      remove: [INBOX]\n"
    )

    UNMARKED_REMOVE = (
        "filters:\n"
        "  - match:\n"
        "      from: shop.example.com\n"
        "    action:\n"
        "      add: [Lists/Commercial]\n"
        "      remove: [INBOX]\n"
    )

    def test_sweep_does_not_move_keep_in_inbox_rule(self):
        """keepInInbox + move_to_folders: sweep must not move anything."""
        spec = self._derive_outlook_action(self.KEEP_PLUS_REMOVE, archive=False)
        client = self._sweep(spec)
        client.move_message.assert_not_called()

    def test_sweep_does_not_move_keep_in_inbox_rule_under_archive_flag(self):
        """Same, with --outlook-archive-on-remove-inbox.

        Regression: the archive branch set `moveToFolder: Archive` without
        checking the marker, and every consumer prioritises an explicit
        destination — so the sweep moved mail to Archive despite keepInInbox.
        """
        spec = self._derive_outlook_action(self.KEEP_PLUS_REMOVE, archive=True)
        client = self._sweep(spec)
        client.move_message.assert_not_called()

    def test_sweep_still_moves_unmarked_rule_under_archive_flag(self):
        """Contrast: an unmarked remove:[INBOX] rule must still be archived."""
        spec = self._derive_outlook_action(self.UNMARKED_REMOVE, archive=True)
        client = self._sweep(spec)
        self.assertEqual(2, client.move_message.call_count)


class TestSweepCategoriesOnlyExplicitDestination(unittest.TestCase):
    """`sweep --dry-run` must report what the live run will actually do.

    Regression: sweep gated `folder_paths` on `move_to_folders` alone, but
    `_resolve_destination_folder` honours an explicit `moveToFolder` regardless
    — reading the map on the dry-run branch and calling `ensure_folder_path()`
    on the live one. Under `--categories-only` the map was empty, so dry-run
    resolved None and reported zero moves while the live run moved mail.

    A dry run that under-reports is worse than no dry run: the whole
    plan-then-apply discipline rests on the preview being honest.
    """

    FILTERS = [
        {
            "match": {"from": "sec.example.net"},
            "action": {"add": ["Security/Alerts"], "moveToFolder": "Security/Alerts"},
        }
    ]
    NO_DEST = [
        {
            "match": {"from": "a@example.com"},
            "action": {"add": ["Tech/Grafana"], "noMoveToFolder": True},
        }
    ]

    def _sweep(self, filters: list[dict], dry_run: bool):
        client = MagicMock()
        client.get_folder_path_map.return_value = {"Security/Alerts": "real-sec-id"}
        client.ensure_folder_path.return_value = "real-sec-id"
        client.search_inbox_messages.return_value = ["m1", "m2"]
        payload = OutlookRulesSweepPayload(
            client=client, config_path="/t.yaml", dry_run=dry_run, move_to_folders=False
        )
        with patch("core.yamlio.load_config", return_value={"filters": filters}):
            envelope = OutlookRulesSweepProcessor().process(payload)
        self.assertEqual(envelope.status, "success")
        result = envelope.payload
        self.assertIsNotNone(result)
        return cast(OutlookRulesSweepResult, result).moved, client

    def test_dry_run_count_matches_the_live_run(self):
        """The headline assertion: same count, whatever the flags."""
        dry_moved, dry_client = self._sweep(self.FILTERS, dry_run=True)
        live_moved, live_client = self._sweep(self.FILTERS, dry_run=False)

        self.assertEqual(2, dry_moved)
        self.assertEqual(dry_moved, live_moved, "dry-run must not under-report")
        # Dry-run really was a preview: it reported moves without making any.
        dry_client.move_message.assert_not_called()
        self.assertEqual(2, live_client.move_message.call_count)

    def test_no_explicit_destination_skips_the_map(self):
        """Contrast: nothing to resolve means no extra Graph call."""
        moved, client = self._sweep(self.NO_DEST, dry_run=True)
        self.assertEqual(0, moved)
        client.get_folder_path_map.assert_not_called()

    def test_dry_run_matches_live_for_a_folder_missing_from_the_cache(self):
        """A folder absent from the cached snapshot must not zero the dry-run.

        Regression: dry-run resolved through the cached `folders_all` map while
        the live branch calls `ensure_folder_path`, a fresh Graph lookup that
        also creates the folder. A newly created or renamed destination was
        therefore absent from the snapshot, so dry-run returned None and
        reported zero moves while the live run resolved it and moved mail.

        A cache miss now falls back to the path itself. That is not a Graph id,
        but the sweep loop only tests truthiness to decide whether a move
        happens, and nothing in the dry-run path sends the value anywhere — the
        preview must not call `ensure_folder_path`, because previews must not
        create folders.
        """
        filters = [
            {
                "match": {"from": "sec.example.net"},
                "action": {"add": ["Security/Alerts"], "moveToFolder": "Brand/New"},
            }
        ]

        def run(dry_run: bool):
            client = MagicMock()
            # The cached snapshot predates the folder's creation.
            client.get_folder_path_map.return_value = {"Security/Alerts": "old-id"}
            client.ensure_folder_path.side_effect = lambda p: f"fresh:{p}"
            client.search_inbox_messages.return_value = ["m1", "m2"]
            payload = OutlookRulesSweepPayload(
                client=client,
                config_path="/t.yaml",
                dry_run=dry_run,
                move_to_folders=False,
            )
            with patch("core.yamlio.load_config", return_value={"filters": filters}):
                envelope = OutlookRulesSweepProcessor().process(payload)
            self.assertEqual(envelope.status, "success")
            result = envelope.payload
            self.assertIsNotNone(result)
            return cast(OutlookRulesSweepResult, result).moved, client

        dry_moved, dry_client = run(True)
        live_moved, live_client = run(False)

        self.assertEqual(2, dry_moved)
        self.assertEqual(dry_moved, live_moved, "dry-run must not under-report")
        # Still a preview: no move, and crucially no folder created.
        dry_client.move_message.assert_not_called()
        dry_client.ensure_folder_path.assert_not_called()
        self.assertEqual(2, live_client.move_message.call_count)


if __name__ == "__main__":
    unittest.main()
