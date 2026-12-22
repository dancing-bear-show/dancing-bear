"""Tests for mail/outlook/producers.py: categories and folders producers."""

import unittest
from io import StringIO

from core.pipeline import ResultEnvelope
from mail.outlook.processors_calendar import (
    OutlookCategoriesExportResult,
    OutlookCategoriesListResult,
    OutlookCategoriesSyncResult,
    OutlookFoldersSyncResult,
)
from mail.outlook.producers import (
    OutlookCategoriesExportProducer,
    OutlookCategoriesListProducer,
    OutlookCategoriesSyncProducer,
    OutlookFoldersSyncProducer,
)
from tests.fixtures import capture_stdout, test_path
from tests.mail_tests.outlook.producers_helpers import _writer


class TestOutlookCategoriesListProducer(unittest.TestCase):
    """Tests for OutlookCategoriesListProducer."""

    def test_success_with_categories(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookCategoriesListResult(
                categories=[
                    {"id": "cat-1", "name": "Work"},
                    {"id": "cat-2", "name": "Personal"},
                ]
            ),
        )
        producer = OutlookCategoriesListProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("cat-1", buf.getvalue())
        self.assertIn("Work", buf.getvalue())
        self.assertIn("Personal", buf.getvalue())

    def test_empty_categories(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookCategoriesListResult(categories=[]),
        )
        producer = OutlookCategoriesListProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("No categories", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to list categories."),
            ("error key", {"error": "API down"}, "API down"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookCategoriesListProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookCategoriesListProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to list categories.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookCategoriesListProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookCategoriesListResult(categories=[]),
            )
        )
        self.assertNotIn("Failed to list categories", buf.getvalue())


class TestOutlookCategoriesExportProducer(unittest.TestCase):
    """Tests for OutlookCategoriesExportProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookCategoriesExportResult(count=3, out_path=test_path("cats.yaml")),
        )
        producer = OutlookCategoriesExportProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Exported 3 categories", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to export categories."),
            ("error key", {"error": "Disk full"}, "Disk full"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookCategoriesExportProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookCategoriesExportProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to export categories.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookCategoriesExportProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookCategoriesExportResult(count=0, out_path="/tmp/out.yaml"),  # nosec B108 - test fixture path, never written
            )
        )
        self.assertNotIn("Failed to export categories", buf.getvalue())


class TestOutlookCategoriesSyncProducer(unittest.TestCase):
    """Tests for OutlookCategoriesSyncProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookCategoriesSyncResult(created=2, skipped=5),
        )
        producer = OutlookCategoriesSyncProducer(dry_run=False)

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("sync complete", buf.getvalue())
        self.assertIn("Created: 2", buf.getvalue())
        self.assertIn("Skipped: 5", buf.getvalue())

    def test_dry_run(self):
        buf = StringIO()
        producer = OutlookCategoriesSyncProducer(dry_run=True, writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookCategoriesSyncResult(created=1, skipped=0),
            )
        )
        self.assertIn("[dry-run]", buf.getvalue())
        self.assertIn("Created: 1", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to sync categories."),
            ("error key", {"error": "Token expired"}, "Token expired"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookCategoriesSyncProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookCategoriesSyncProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to sync categories.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookCategoriesSyncProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookCategoriesSyncResult(created=0, skipped=0),
            )
        )
        self.assertNotIn("Failed to sync categories", buf.getvalue())


class TestOutlookFoldersSyncProducer(unittest.TestCase):
    """Tests for OutlookFoldersSyncProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookFoldersSyncResult(created=1, skipped=10),
        )
        producer = OutlookFoldersSyncProducer(dry_run=False)

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("sync complete", buf.getvalue())
        self.assertIn("Created: 1", buf.getvalue())

    def test_dry_run(self):
        buf = StringIO()
        producer = OutlookFoldersSyncProducer(dry_run=True, writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookFoldersSyncResult(created=3, skipped=2),
            )
        )
        self.assertIn("[dry-run]", buf.getvalue())
        self.assertIn("Created: 3", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to sync folders."),
            ("error key", {"error": "Folder not found"}, "Folder not found"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookFoldersSyncProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookFoldersSyncProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to sync folders.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookFoldersSyncProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookFoldersSyncResult(created=0, skipped=0),
            )
        )
        self.assertNotIn("Failed to sync folders", buf.getvalue())
