"""Tests for mail/labels/commands_doctor.py: the doctor report and run_labels_doctor.

Covers _print_doctor_report, _redirect_imap_labels and run_labels_doctor.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from tests.fixtures import capture_stdout
from tests.mail_tests.fixtures import (
    make_args,
    make_label_with_visibility,
    make_user_label,
)
from tests.mail_tests.labels.commands_doctor_helpers import ExtendedFakeGmailClient

# ---------------------------------------------------------------------------
# _print_doctor_report (lines 9-20)
# ---------------------------------------------------------------------------


class TestPrintDoctorReport(unittest.TestCase):
    """Tests for _print_doctor_report."""

    @classmethod
    def setUpClass(cls):
        from mail.labels.commands_doctor import _print_doctor_report

        cls.print_report = staticmethod(_print_doctor_report)

    def _make_info(self, **overrides) -> dict:
        base = {
            "total": 10,
            "duplicates": [],
            "max_depth": 2,
            "top_counts": {"Work": 3},
            "vis_label": {"labelShow": 8},
            "vis_message": {"show": 8},
            "imapish": [],
            "unset_visibility": [],
        }
        base.update(overrides)
        return base

    def test_prints_total(self):
        with capture_stdout() as buf:
            self.print_report(self._make_info(total=42))
        self.assertIn("42", buf.getvalue())

    def test_prints_duplicates_with_names(self):
        info = self._make_info(duplicates=["Dup1", "Dup2"])
        with capture_stdout() as buf:
            self.print_report(info)
        out = buf.getvalue()
        self.assertIn("Dup1", out)
        self.assertIn("Dup2", out)

    def test_prints_no_duplicates(self):
        with capture_stdout() as buf:
            self.print_report(self._make_info(duplicates=[]))
        self.assertIn("Duplicates: 0", buf.getvalue())

    def test_prints_imap_labels_with_names(self):
        info = self._make_info(imapish=["IMAP/Folder", "[Gmail]/Trash"])
        with capture_stdout() as buf:
            self.print_report(info)
        out = buf.getvalue()
        self.assertIn("IMAP/Folder", out)
        self.assertIn("[Gmail]/Trash", out)

    def test_prints_imap_labels_empty(self):
        with capture_stdout() as buf:
            self.print_report(self._make_info(imapish=[]))
        self.assertIn("IMAP-style labels: 0", buf.getvalue())

    def test_prints_unset_visibility_count(self):
        with capture_stdout() as buf:
            self.print_report(self._make_info(unset_visibility=["A", "B", "C"]))
        self.assertIn("Unset visibility count: 3", buf.getvalue())


# ---------------------------------------------------------------------------
# _redirect_imap_labels (lines 51-78)
# ---------------------------------------------------------------------------


class TestRedirectImapLabels(unittest.TestCase):
    """Tests for _redirect_imap_labels."""

    @classmethod
    def setUpClass(cls):
        from mail.labels.commands_doctor import _redirect_imap_labels

        cls.redirect = staticmethod(_redirect_imap_labels)

    def test_no_specs_returns_zero(self):
        client = ExtendedFakeGmailClient()
        with capture_stdout():
            result = self.redirect(client, [])
        self.assertEqual(result, 0)

    def test_invalid_spec_no_equals_returns_zero(self):
        client = ExtendedFakeGmailClient()
        with capture_stdout():
            result = self.redirect(client, ["NoEqualsSign"])
        self.assertEqual(result, 0)

    def test_skips_missing_old_label(self):
        client = ExtendedFakeGmailClient(
            labels=[
                make_user_label("NewLabel", "NEW_ID"),
            ]
        )
        with capture_stdout() as buf:
            result = self.redirect(client, ["MissingOld=NewLabel"])
        self.assertEqual(result, 0)
        self.assertIn("Skip redirect", buf.getvalue())

    def test_skips_when_ensure_label_returns_empty(self):
        client = ExtendedFakeGmailClient(
            labels=[
                make_user_label("OldLabel", "OLD_ID"),
            ]
        )
        client.ensure_label = MagicMock(return_value="")
        with capture_stdout() as buf:
            result = self.redirect(client, ["OldLabel=MissingNew"])
        self.assertEqual(result, 0)
        self.assertIn("Skip redirect", buf.getvalue())

    def test_redirects_messages_and_returns_count(self):
        client = ExtendedFakeGmailClient(
            labels=[
                make_user_label("OldLabel", "OLD_ID"),
                make_user_label("NewLabel", "NEW_ID"),
            ]
        )
        client.list_message_ids = MagicMock(return_value=["m1", "m2"])
        with patch("mail.utils.batch.apply_in_chunks") as mock_apply, capture_stdout() as buf:
            result = self.redirect(client, ["OldLabel=NewLabel"])
        self.assertEqual(result, 1)
        mock_apply.assert_called_once()
        self.assertIn("Redirected", buf.getvalue())

    def test_creates_label_when_new_is_absent(self):
        client = ExtendedFakeGmailClient(
            labels=[
                make_user_label("OldLabel", "OLD_ID"),
            ]
        )
        client.list_message_ids = MagicMock(return_value=["m1"])
        with patch("mail.utils.batch.apply_in_chunks"), capture_stdout():
            result = self.redirect(client, ["OldLabel=BrandNewLabel"])
        self.assertEqual(result, 1)
        names = [lab["name"] for lab in client.labels]
        self.assertIn("BrandNewLabel", names)


# ---------------------------------------------------------------------------
# run_labels_doctor (lines 94-114)
# ---------------------------------------------------------------------------


class TestRunLabelsDoctor(unittest.TestCase):
    """Tests for run_labels_doctor."""

    def _analyze_stub(self):
        return {
            "total": 2,
            "duplicates": [],
            "max_depth": 1,
            "top_counts": {},
            "vis_label": {},
            "vis_message": {},
            "imapish": [],
            "unset_visibility": [],
        }

    def _run_doctor(self, labels, **kwargs):
        client = ExtendedFakeGmailClient(labels=labels)
        args = make_args(
            set_visibility=kwargs.get("set_visibility", False),
            imap_redirect=kwargs.get("imap_redirect", None),
            imap_delete=kwargs.get("imap_delete", None),
            use_cache=False,
            cache_ttl=300,
        )
        with (
            patch("mail.utils.cli_helpers.gmail_provider_from_args", return_value=client),
            patch("mail.labels.commands_plan._analyze_labels", return_value=self._analyze_stub()),
            capture_stdout() as buf,
        ):
            from mail.labels.commands_doctor import run_labels_doctor

            rc = run_labels_doctor(args)
        return rc, buf.getvalue(), client

    def test_happy_path_returns_zero(self):
        rc, out, _ = self._run_doctor([make_user_label("Work", "L1")])
        self.assertEqual(rc, 0)
        self.assertIn("Total labels", out)

    def test_set_visibility_updates_labels(self):
        labels = [make_user_label("Work", "L1")]  # missing visibility fields
        rc, out, _ = self._run_doctor(labels, set_visibility=True)
        self.assertEqual(rc, 0)
        self.assertIn("Updated visibility", out)
        self.assertIn("Applied 1 change", out)

    def test_no_changes_does_not_print_applied(self):
        labels = [make_label_with_visibility("Work", "L1")]
        rc, out, _ = self._run_doctor(labels, set_visibility=True)
        self.assertEqual(rc, 0)
        self.assertNotIn("Applied", out)

    def test_imap_delete_removes_label(self):
        labels = [make_user_label("IMAP/Folder", "L1")]
        rc, out, _ = self._run_doctor(labels, imap_delete=["IMAP/Folder"])
        self.assertEqual(rc, 0)
        self.assertIn("Deleted label", out)
        self.assertIn("Applied 1 change", out)

    def test_imap_redirect_delegates_to_redirect_fn(self):
        labels = [
            make_user_label("OldLabel", "OLD_ID"),
            make_user_label("NewLabel", "NEW_ID"),
        ]
        client = ExtendedFakeGmailClient(labels=labels)
        args = make_args(
            set_visibility=False,
            imap_redirect=["OldLabel=NewLabel"],
            imap_delete=None,
            use_cache=False,
            cache_ttl=300,
        )
        with (
            patch("mail.utils.cli_helpers.gmail_provider_from_args", return_value=client),
            patch("mail.labels.commands_plan._analyze_labels", return_value=self._analyze_stub()),
            patch(
                "mail.labels.commands_doctor._redirect_imap_labels", return_value=2
            ) as mock_redir,
            capture_stdout() as buf,
        ):
            from mail.labels.commands_doctor import run_labels_doctor

            rc = run_labels_doctor(args)
        self.assertEqual(rc, 0)
        mock_redir.assert_called_once_with(client, ["OldLabel=NewLabel"])
        self.assertIn("Applied 2 change", buf.getvalue())

    def test_run_labels_doctor_authenticate_failure_propagates_before_report(self):
        client = ExtendedFakeGmailClient(labels=[make_user_label("Work", "L1")])
        args = make_args(set_visibility=True, imap_redirect=None, imap_delete=None)
        with (
            patch("mail.utils.cli_helpers.gmail_provider_from_args", return_value=client),
            patch.object(client, "authenticate", side_effect=RuntimeError("auth failed")),
            patch("mail.labels.commands_plan._analyze_labels") as mock_analyze,
            capture_stdout() as buf,
        ):
            from mail.labels.commands_doctor import run_labels_doctor

            with self.assertRaisesRegex(RuntimeError, "auth failed"):
                run_labels_doctor(args)
        mock_analyze.assert_not_called()
        self.assertEqual(buf.getvalue(), "")
