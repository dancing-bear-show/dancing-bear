"""Tests for mail/labels/commands_doctor.py: pruning, deleting and sweeping labels.

Covers _prune_one_label, run_labels_prune_empty, run_labels_delete,
_sweep_one_parent and run_labels_sweep_parents.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from tests.fixtures import capture_stdout
from tests.mail_tests.fixtures import (
    FakeGmailClient,
    make_args,
    make_user_label,
)
from tests.mail_tests.labels.commands_doctor_helpers import ExtendedFakeGmailClient

# ---------------------------------------------------------------------------
# _prune_one_label (lines 138-148)
# ---------------------------------------------------------------------------


class TestPruneOneLabel(unittest.TestCase):
    """Tests for _prune_one_label."""

    @classmethod
    def setUpClass(cls):
        from mail.labels.commands_doctor import _prune_one_label

        cls.prune = staticmethod(_prune_one_label)

    def test_dry_run_does_not_delete(self):
        client = FakeGmailClient(labels=[make_user_label("Empty", "L1")])
        lab = make_user_label("Empty", "L1")
        with capture_stdout() as buf:
            result = self.prune(client, lab, dry_run=True, sleep_s=0.0)
        self.assertFalse(result)
        self.assertIn("Would delete", buf.getvalue())
        self.assertEqual(len(client.labels), 1)

    def test_live_run_deletes_label(self):
        client = FakeGmailClient(labels=[make_user_label("Empty", "L1")])
        lab = make_user_label("Empty", "L1")
        with patch("time.sleep"), capture_stdout():
            result = self.prune(client, lab, dry_run=False, sleep_s=0.0)
        self.assertTrue(result)
        self.assertEqual(len(client.labels), 0)

    def test_sleep_called_when_sleep_s_positive(self):
        client = FakeGmailClient(labels=[make_user_label("Empty", "L1")])
        lab = make_user_label("Empty", "L1")
        with patch("time.sleep") as mock_sleep, capture_stdout():
            self.prune(client, lab, dry_run=False, sleep_s=0.5)
        mock_sleep.assert_called_once_with(0.5)

    def test_returns_false_when_delete_fails_all_retries(self):
        client = MagicMock()
        client.delete_label.side_effect = Exception("API error")
        lab = make_user_label("Empty", "L1")
        with patch("time.sleep"), capture_stdout():
            result = self.prune(client, lab, dry_run=False, sleep_s=0.0)
        self.assertFalse(result)


# ---------------------------------------------------------------------------
# run_labels_prune_empty (lines 151-171)
# ---------------------------------------------------------------------------


class TestRunLabelsPruneEmpty(unittest.TestCase):
    """Tests for run_labels_prune_empty."""

    def _run_prune(self, labels, dry_run=False, limit=0, sleep_sec=0.0, filters=None, force=False):
        client = FakeGmailClient(labels=labels, filters=filters or [])
        args = make_args(dry_run=dry_run, limit=limit, sleep_sec=sleep_sec, force=force)
        with (
            patch("mail.utils.cli_helpers.gmail_provider_from_args", return_value=client),
            patch("time.sleep"),
            capture_stdout() as buf,
        ):
            from mail.labels.commands_doctor import run_labels_prune_empty

            rc = run_labels_prune_empty(args)
        return rc, buf.getvalue(), client

    def test_deletes_empty_user_labels(self):
        labels = [
            make_user_label("Empty1", "L1", messages=0),
            make_user_label("HasMessages", "L2", messages=5),
        ]
        rc, out, _ = self._run_prune(labels)
        self.assertEqual(rc, 0)
        self.assertIn("Prune complete", out)
        self.assertIn("Deleted: 1", out)

    def test_dry_run_does_not_delete(self):
        labels = [make_user_label("Empty1", "L1", messages=0)]
        rc, out, client = self._run_prune(labels, dry_run=True)
        self.assertEqual(rc, 0)
        self.assertIn("Would delete", out)
        self.assertIn("Deleted: 0", out)
        self.assertEqual(len(client.labels), 1)

    def test_limit_caps_deleted_count(self):
        labels = [
            make_user_label("E1", "L1", messages=0),
            make_user_label("E2", "L2", messages=0),
            make_user_label("E3", "L3", messages=0),
        ]
        rc, out, _ = self._run_prune(labels, limit=2)
        self.assertEqual(rc, 0)
        self.assertIn("Deleted: 2", out)

    def test_no_empty_labels_produces_zero_deleted(self):
        labels = [make_user_label("Full", "L1", messages=10)]
        rc, out, _ = self._run_prune(labels)
        self.assertEqual(rc, 0)
        self.assertIn("Deleted: 0", out)

    def test_keeps_empty_label_targeted_by_filter(self):
        """An archive-on-arrival rule leaves its label empty; it is not dead."""
        labels = [make_user_label("Finance/TD", "L1", messages=0)]
        filters = [
            {
                "id": "F1",
                "criteria": {"from": "td.com"},
                "action": {"addLabelIds": ["L1"], "removeLabelIds": ["INBOX"]},
            }
        ]
        rc, out, client = self._run_prune(labels, filters=filters)
        self.assertEqual(rc, 0)
        self.assertIn("Keeping label: Finance/TD", out)
        self.assertIn("Deleted: 0", out)
        self.assertIn("Kept: 1", out)
        self.assertEqual(len(client.labels), 1)

    def test_keeps_label_referenced_only_via_remove(self):
        labels = [make_user_label("Archived", "L1", messages=0)]
        filters = [
            {"id": "F1", "criteria": {"from": "x.com"}, "action": {"removeLabelIds": ["L1"]}}
        ]
        _, out, client = self._run_prune(labels, filters=filters)
        self.assertIn("Keeping label: Archived", out)
        self.assertEqual(len(client.labels), 1)

    def test_keeps_empty_parent_of_filter_targeted_child(self):
        """Deleting a parent deletes its children, so ancestors are protected."""
        labels = [
            make_user_label("Finance", "P1", messages=0),
            make_user_label("Finance/TD", "L1", messages=0),
        ]
        filters = [{"id": "F1", "criteria": {"from": "td.com"}, "action": {"addLabelIds": ["L1"]}}]
        _, out, client = self._run_prune(labels, filters=filters)
        self.assertIn("Keeping label: Finance (parent of a filter-targeted label)", out)
        self.assertIn("Keeping label: Finance/TD (targeted by a filter)", out)
        self.assertIn("Deleted: 0", out)
        self.assertEqual(len(client.labels), 2)

    def test_prunes_unreferenced_label_alongside_protected_one(self):
        labels = [
            make_user_label("Finance/TD", "L1", messages=0),
            make_user_label("Dead", "L2", messages=0),
        ]
        filters = [{"id": "F1", "criteria": {"from": "td.com"}, "action": {"addLabelIds": ["L1"]}}]
        _, out, client = self._run_prune(labels, filters=filters)
        self.assertIn("Deleted: 1", out)
        self.assertEqual([lab["name"] for lab in client.labels], ["Finance/TD"])

    def test_force_deletes_filter_targeted_label(self):
        labels = [make_user_label("Finance/TD", "L1", messages=0)]
        filters = [{"id": "F1", "criteria": {"from": "td.com"}, "action": {"addLabelIds": ["L1"]}}]
        _, out, client = self._run_prune(labels, filters=filters, force=True)
        self.assertIn("Deleted: 1", out)
        self.assertNotIn("Keeping label", out)
        self.assertEqual(client.labels, [])

    def test_dry_run_reports_protection_without_deleting(self):
        labels = [
            make_user_label("Finance/TD", "L1", messages=0),
            make_user_label("Dead", "L2", messages=0),
        ]
        filters = [{"id": "F1", "criteria": {"from": "td.com"}, "action": {"addLabelIds": ["L1"]}}]
        _, out, client = self._run_prune(labels, filters=filters, dry_run=True)
        self.assertIn("Keeping label: Finance/TD", out)
        self.assertIn("Would delete label: Dead", out)
        self.assertNotIn("Would delete label: Finance/TD", out)
        self.assertEqual(len(client.labels), 2)

    def test_skips_filter_lookup_when_no_empty_labels(self):
        """No empty labels means no prune work, so skip the list_filters call."""
        from mail.labels.commands_doctor import _partition_prunable

        client = FakeGmailClient(labels=[make_user_label("Full", "L1", messages=5)])
        with patch.object(client, "list_filters", wraps=client.list_filters) as spy:
            prunable, skipped = _partition_prunable(client, client.labels)
        self.assertEqual(prunable, [])
        self.assertEqual(skipped, {})
        spy.assert_not_called()

    def test_queries_filters_when_empty_labels_exist(self):
        """Counterpart: with work to do, the filter lookup must still happen."""
        from mail.labels.commands_doctor import _partition_prunable

        client = FakeGmailClient(labels=[make_user_label("Dead", "L1", messages=0)])
        with patch.object(client, "list_filters", wraps=client.list_filters) as spy:
            prunable, _ = _partition_prunable(client, client.labels)
        self.assertEqual([lab["name"] for lab in prunable], ["Dead"])
        spy.assert_called_once()

    def test_unknown_label_id_in_filter_is_ignored(self):
        """A filter referencing a deleted label must not crash the prune."""
        labels = [make_user_label("Dead", "L2", messages=0)]
        filters = [{"id": "F1", "criteria": {"from": "x.com"}, "action": {"addLabelIds": ["GONE"]}}]
        rc, out, client = self._run_prune(labels, filters=filters)
        self.assertEqual(rc, 0)
        self.assertIn("Deleted: 1", out)
        self.assertEqual(client.labels, [])


# ---------------------------------------------------------------------------
# run_labels_delete (lines 368-382)
# ---------------------------------------------------------------------------


class TestRunLabelsDelete(unittest.TestCase):
    """Tests for run_labels_delete."""

    def _run_delete(self, labels, name):
        client = ExtendedFakeGmailClient(labels=labels)
        args = make_args(name=name)
        with (
            patch("mail.utils.cli_helpers.gmail_provider_from_args", return_value=client),
            capture_stdout() as buf,
        ):
            from mail.labels.commands_doctor import run_labels_delete

            rc = run_labels_delete(args)
        return rc, buf.getvalue(), client

    def test_deletes_existing_label_returns_zero(self):
        labels = [make_user_label("ToDelete", "L1")]
        rc, out, client = self._run_delete(labels, "ToDelete")
        self.assertEqual(rc, 0)
        self.assertIn("Deleted label", out)
        self.assertEqual(len(client.labels), 0)

    def test_returns_one_when_label_not_found(self):
        rc, out, _ = self._run_delete([], "Missing")
        self.assertEqual(rc, 1)
        self.assertIn("Label not found", out)


# ---------------------------------------------------------------------------
# _sweep_one_parent (lines 385-406)
# ---------------------------------------------------------------------------


class TestSweepOneParent(unittest.TestCase):
    """Tests for _sweep_one_parent."""

    @classmethod
    def setUpClass(cls):
        from mail.labels.commands_doctor import _sweep_one_parent

        cls.sweep_one = staticmethod(_sweep_one_parent)

    def _make_args(self, pages=1, batch_size=50):
        return make_args(pages=pages, batch_size=batch_size)

    def test_no_child_labels_returns_zero(self):
        client = ExtendedFakeGmailClient(labels=[make_user_label("Work", "W")])
        name_to_id = {"Work": "W"}
        with capture_stdout() as buf:
            result = self.sweep_one(client, name_to_id, "Work", self._make_args(), dry_run=False)
        self.assertEqual(result, 0)
        self.assertIn("No child labels", buf.getvalue())

    def test_dry_run_returns_message_count_without_modifying(self):
        client = ExtendedFakeGmailClient(
            labels=[
                make_user_label("Work", "W"),
                make_user_label("Work/Projects", "WP"),
            ]
        )
        client.list_message_ids = MagicMock(return_value=["m1", "m2", "m3"])
        name_to_id = {"Work": "W", "Work/Projects": "WP"}
        with capture_stdout() as buf:
            result = self.sweep_one(client, name_to_id, "Work", self._make_args(), dry_run=True)
        self.assertEqual(result, 3)
        self.assertIn("Would add to 3 messages", buf.getvalue())
        self.assertEqual(client.modified_batches, [])

    def test_live_run_adds_parent_label_to_messages(self):
        client = ExtendedFakeGmailClient(
            labels=[
                make_user_label("Work", "W"),
                make_user_label("Work/Projects", "WP"),
            ]
        )
        client.list_message_ids = MagicMock(return_value=["m1", "m2"])
        name_to_id = {"Work": "W", "Work/Projects": "WP"}
        with patch("mail.utils.batch.apply_in_chunks") as mock_apply, capture_stdout() as buf:
            result = self.sweep_one(client, name_to_id, "Work", self._make_args(), dry_run=False)
        self.assertEqual(result, 2)
        mock_apply.assert_called_once()
        self.assertIn("Added to 2 messages", buf.getvalue())

    def test_creates_parent_label_when_missing_from_map(self):
        client = ExtendedFakeGmailClient(
            labels=[
                make_user_label("Work/Projects", "WP"),
            ]
        )
        client.list_message_ids = MagicMock(return_value=["m1"])
        with patch("mail.utils.batch.apply_in_chunks"), capture_stdout():
            result = self.sweep_one(
                client,
                {"Work/Projects": "WP"},
                "Work",
                self._make_args(),
                dry_run=False,
            )
        self.assertEqual(result, 1)
        names = [lab["name"] for lab in client.labels]
        self.assertIn("Work", names)


# ---------------------------------------------------------------------------
# run_labels_sweep_parents (lines 409-423)
# ---------------------------------------------------------------------------


class TestRunLabelsSweepParents(unittest.TestCase):
    """Tests for run_labels_sweep_parents."""

    def _run_sweep_parents(self, labels, names, dry_run=False, pages=1, batch_size=50):
        client = ExtendedFakeGmailClient(labels=labels)
        args = make_args(names=names, dry_run=dry_run, pages=pages, batch_size=batch_size)
        with (
            patch("mail.utils.cli_helpers.gmail_provider_from_args", return_value=client),
            capture_stdout() as buf,
        ):
            from mail.labels.commands_doctor import run_labels_sweep_parents

            rc = run_labels_sweep_parents(args)
        return rc, buf.getvalue(), client

    def test_happy_path_returns_zero_and_reports_touched(self):
        labels = [
            make_user_label("Work", "W"),
            make_user_label("Work/Projects", "WP"),
        ]
        with patch("mail.labels.commands_doctor._sweep_one_parent", return_value=2):
            rc, out, _ = self._run_sweep_parents(labels, "Work")
        self.assertEqual(rc, 0)
        self.assertIn("Messages touched: 2", out)

    def test_empty_names_produces_zero_touched(self):
        rc, out, _ = self._run_sweep_parents([], "")
        self.assertEqual(rc, 0)
        self.assertIn("Messages touched: 0", out)

    def test_multiple_parents_accumulates_count(self):
        labels = [
            make_user_label("Work", "W"),
            make_user_label("Work/Projects", "WP"),
            make_user_label("Lists", "LS"),
            make_user_label("Lists/Newsletters", "LN"),
        ]
        with patch("mail.labels.commands_doctor._sweep_one_parent", return_value=3):
            rc, out, _ = self._run_sweep_parents(labels, "Work,Lists")
        self.assertEqual(rc, 0)
        self.assertIn("Messages touched: 6", out)


if __name__ == "__main__":
    unittest.main()
