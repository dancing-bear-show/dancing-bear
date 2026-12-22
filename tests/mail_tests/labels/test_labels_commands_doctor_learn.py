"""Tests for mail/labels/commands_doctor.py: learning label suggestions.

Covers run_labels_learn, _apply_one_suggestion and
_maybe_sweep_after_suggestions.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tests.fixtures import capture_stdout
from tests.mail_tests.fixtures import (
    FakeGmailClient,
    make_args,
)
from tests.mail_tests.labels.commands_doctor_helpers import ExtendedFakeGmailClient

# ---------------------------------------------------------------------------
# run_labels_learn (lines 250-294)
# ---------------------------------------------------------------------------


class TestRunLabelsLearn(unittest.TestCase):
    """Tests for run_labels_learn."""

    def _make_learn_args(self, out_path, days=30, min_count=5, protect=None, only_inbox=False):
        return make_args(
            credentials="cred.json",
            token="tok.json",  # nosec B106 - test file path
            cache=None,
            days=days,
            min_count=min_count,
            protect=protect or [],
            only_inbox=only_inbox,
            out=out_path,
        )

    def _run_learn(self, messages, args):
        client = ExtendedFakeGmailClient()
        client.list_message_ids = MagicMock(return_value=[m["id"] for m in messages])
        client.get_messages_metadata = MagicMock(return_value=messages)
        client.headers_to_dict = MagicMock(side_effect=lambda m: m.get("_headers", {}))

        with (
            patch(
                "mail.config_resolver.resolve_paths_profile", return_value=("cred.json", "tok.json")
            ),
            patch("mail.gmail_api.GmailClient", return_value=client),
            patch("mail.utils.filters.build_gmail_query", return_value="in:inbox"),
            capture_stdout() as buf,
        ):
            from mail.labels.commands_doctor import run_labels_learn

            rc = run_labels_learn(args)
        return rc, buf.getvalue()

    def test_promotions_label_suggestion_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "suggestions.yaml")
            msgs = [
                {
                    "id": "m1",
                    "_headers": {"from": "promo@shop.com"},
                    "labelIds": ["CATEGORY_PROMOTIONS"],
                },
                {
                    "id": "m2",
                    "_headers": {"from": "promo@shop.com"},
                    "labelIds": ["CATEGORY_PROMOTIONS"],
                },
            ]
            args = self._make_learn_args(out_path, min_count=1)
            rc, out = self._run_learn(msgs, args)
        self.assertEqual(rc, 0)
        self.assertIn("suggestions", out)

    def test_below_min_count_produces_zero_suggestions(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "suggestions.yaml")
            msgs = [
                {
                    "id": "m1",
                    "_headers": {"from": "promo@shop.com"},
                    "labelIds": ["CATEGORY_PROMOTIONS"],
                },
            ]
            args = self._make_learn_args(out_path, min_count=999)
            rc, out = self._run_learn(msgs, args)
        self.assertEqual(rc, 0)
        self.assertIn("0 suggestions", out)

    def test_protected_sender_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "suggestions.yaml")
            msgs = [
                {
                    "id": f"m{i}",
                    "_headers": {"from": "promo@protected.com"},
                    "labelIds": ["CATEGORY_PROMOTIONS"],
                }
                for i in range(3)
            ]
            args = self._make_learn_args(out_path, min_count=1, protect=["@protected.com"])
            rc, out = self._run_learn(msgs, args)
        self.assertEqual(rc, 0)
        self.assertIn("0 suggestions", out)

    def test_domain_with_list_unsubscribe_header_gets_newsletter_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "suggestions.yaml")
            msgs = [
                {
                    "id": f"m{i}",
                    "_headers": {"from": "news@letters.com", "list-unsubscribe": "<url>"},
                    "labelIds": [],
                }
                for i in range(3)
            ]
            args = self._make_learn_args(out_path, min_count=1)
            rc, out = self._run_learn(msgs, args)
        self.assertEqual(rc, 0)
        self.assertIn("1 suggestions", out)

    def test_domain_without_hints_produces_no_suggestion(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "suggestions.yaml")
            msgs = [
                {"id": f"m{i}", "_headers": {"from": f"user{i}@plain.com"}, "labelIds": []}
                for i in range(5)
            ]
            args = self._make_learn_args(out_path, min_count=1)
            rc, out = self._run_learn(msgs, args)
        self.assertEqual(rc, 0)
        self.assertIn("0 suggestions", out)


# ---------------------------------------------------------------------------
# _apply_one_suggestion (lines 297-313)
# ---------------------------------------------------------------------------


class TestApplyOneSuggestion(unittest.TestCase):
    """Tests for _apply_one_suggestion."""

    @classmethod
    def setUpClass(cls):
        from mail.labels.commands_doctor import _apply_one_suggestion

        cls.apply = staticmethod(_apply_one_suggestion)

    def test_missing_domain_returns_false(self):
        client = FakeGmailClient()
        result = self.apply(client, {"label": "Lists/Commercial"}, dry_run=False)
        self.assertFalse(result)

    def test_missing_label_returns_false(self):
        client = FakeGmailClient()
        result = self.apply(client, {"domain": "example.com"}, dry_run=False)
        self.assertFalse(result)

    def test_dry_run_prints_would_create_and_returns_true(self):
        client = FakeGmailClient()
        with (
            patch("mail.utils.filters.action_to_label_changes", return_value=(["LBL_Lists"], [])),
            capture_stdout() as buf,
        ):
            result = self.apply(
                client,
                {"domain": "shop.com", "label": "Lists/Commercial"},
                dry_run=True,
            )
        self.assertTrue(result)
        self.assertIn("Would create", buf.getvalue())
        self.assertEqual(len(client.created_filters), 0)

    def test_live_run_creates_filter_and_returns_true(self):
        client = FakeGmailClient()
        with (
            patch("mail.utils.filters.action_to_label_changes", return_value=(["LBL_Lists"], [])),
            capture_stdout() as buf,
        ):
            result = self.apply(
                client,
                {"domain": "shop.com", "label": "Lists/Commercial"},
                dry_run=False,
            )
        self.assertTrue(result)
        self.assertIn("Created rule", buf.getvalue())
        self.assertEqual(len(client.created_filters), 1)


# ---------------------------------------------------------------------------
# _maybe_sweep_after_suggestions (lines 316-329)
# ---------------------------------------------------------------------------


class TestMaybeSweepAfterSuggestions(unittest.TestCase):
    """Tests for _maybe_sweep_after_suggestions."""

    @classmethod
    def setUpClass(cls):
        from mail.labels.commands_doctor import _maybe_sweep_after_suggestions

        cls.maybe_sweep = staticmethod(_maybe_sweep_after_suggestions)

    def test_no_sweep_days_does_not_call_run_filters_sweep(self):
        args = make_args(sweep_days=None)
        with patch("mail.filters.commands.run_filters_sweep") as mock_sweep:
            self.maybe_sweep(args, dry_run=False)
        mock_sweep.assert_not_called()

    def test_sweep_days_calls_run_filters_sweep_with_correct_days(self):
        args = make_args(
            sweep_days=7,
            credentials="cred.json",
            token="tok.json",  # nosec B106 - test file path
            cache=None,
            config="cfg.yaml",
            pages=2,
            batch_size=50,
        )
        with patch("mail.filters.commands.run_filters_sweep") as mock_sweep, capture_stdout():
            self.maybe_sweep(args, dry_run=True)
        mock_sweep.assert_called_once()
        called_ns = mock_sweep.call_args[0][0]
        self.assertEqual(called_ns.days, 7)
        self.assertFalse(called_ns.only_inbox)
        self.assertTrue(called_ns.dry_run)
