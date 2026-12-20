"""Coverage uplift tests for mail.config_cli.pipeline_audit: AuditFilters processor edge cases and producer output."""

from __future__ import annotations

import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import TestCase

from core.pipeline import ResultEnvelope
from mail.config_cli.pipeline_audit import (
    # Pipeline classes
    AuditFiltersProcessor,
    AuditFiltersProducer,
    AuditFiltersRequest,
    AuditFiltersResult,
)

# ---------------------------------------------------------------------------
# AuditFiltersProcessor — edge cases
# ---------------------------------------------------------------------------


class AuditFiltersProcessorEdgeCaseTests(TestCase):
    """AuditFilters pipeline edge cases not covered by the existing test."""

    def _write_yaml(self, tmpdir: str, filename: str, text: str) -> str:
        p = Path(tmpdir) / filename
        p.write_text(text)
        return str(p)

    def test_empty_in_path_uses_empty_unified(self):
        """in_path='' means no unified config; all exported filters are uncovered."""
        with tempfile.TemporaryDirectory() as tmpdir:
            export_path = self._write_yaml(
                tmpdir,
                "export.yaml",
                "filters:\n  - criteria:\n      from: a@b.com\n    action:\n      addLabels: [L1]\n",
            )
            req = AuditFiltersRequest(in_path="", export_path=export_path)
            result = AuditFiltersProcessor().process(req)
            self.assertTrue(result.ok())
            self.assertEqual(1, result.payload.simple_total)
            self.assertEqual(0, result.payload.covered)
            self.assertEqual(1, result.payload.not_covered)

    def test_empty_export_path_uses_empty_exported(self):
        """export_path='' means no exported filters; totals are all zero."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = self._write_yaml(
                tmpdir,
                "unified.yaml",
                "filters:\n  - match:\n      from: a@b.com\n    action:\n      add: [L1]\n",
            )
            req = AuditFiltersRequest(in_path=in_path, export_path="")
            result = AuditFiltersProcessor().process(req)
            self.assertTrue(result.ok())
            self.assertEqual(0, result.payload.simple_total)
            self.assertEqual(0.0, result.payload.percentage)

    def test_no_simple_filters_percentage_is_zero(self):
        """When simple_total is 0, percentage must be 0.0 (no division by zero)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = self._write_yaml(tmpdir, "unified.yaml", "filters: []\n")
            export_path = self._write_yaml(tmpdir, "export.yaml", "filters: []\n")
            req = AuditFiltersRequest(in_path=in_path, export_path=export_path)
            result = AuditFiltersProcessor().process(req)
            self.assertTrue(result.ok())
            self.assertEqual(0.0, result.payload.percentage)

    def test_percentage_reflects_uncovered_fraction(self):
        """Percentage is the uncovered fraction of simple filters, times 100."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = self._write_yaml(
                tmpdir,
                "unified.yaml",
                "filters:\n  - match:\n      from: a@b.com\n    action:\n      add: [L1]\n",
            )
            export_path = self._write_yaml(
                tmpdir,
                "export.yaml",
                "filters:\n"
                "  - criteria:\n      from: a@b.com\n    action:\n      addLabels: [L1]\n"
                "  - criteria:\n      from: z@z.com\n    action:\n      addLabels: [L1]\n",
            )
            req = AuditFiltersRequest(in_path=in_path, export_path=export_path)
            result = AuditFiltersProcessor().process(req)
            self.assertTrue(result.ok())
            self.assertEqual(2, result.payload.simple_total)
            self.assertEqual(1, result.payload.covered)
            self.assertEqual(1, result.payload.not_covered)
            self.assertAlmostEqual(50.0, result.payload.percentage)

    def test_non_simple_exported_filters_excluded(self):
        """Exported filters with 'query' criterion are not counted as simple."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = self._write_yaml(tmpdir, "unified.yaml", "filters: []\n")
            export_path = self._write_yaml(
                tmpdir,
                "export.yaml",
                "filters:\n  - criteria:\n      query: has:attachment\n    action:\n      addLabels: [L1]\n",
            )
            req = AuditFiltersRequest(in_path=in_path, export_path=export_path)
            result = AuditFiltersProcessor().process(req)
            self.assertTrue(result.ok())
            self.assertEqual(0, result.payload.simple_total)

    def test_missing_samples_appear_in_result(self):
        """missing_samples contains (dest, frm) tuples for uncovered filters."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = self._write_yaml(tmpdir, "unified.yaml", "filters: []\n")
            export_path = self._write_yaml(
                tmpdir,
                "export.yaml",
                "filters:\n  - criteria:\n      from: z@z.com\n    action:\n      addLabels: [MISSING]\n",
            )
            req = AuditFiltersRequest(in_path=in_path, export_path=export_path)
            result = AuditFiltersProcessor().process(req)
            self.assertTrue(result.ok())
            self.assertEqual([("MISSING", "z@z.com")], result.payload.missing_samples)


# ---------------------------------------------------------------------------
# AuditFiltersProducer — output formatting
# ---------------------------------------------------------------------------


class AuditFiltersProducerOutputTests(TestCase):
    """Producer output tests beyond what already exists."""

    def _make_envelope(self, **kwargs) -> ResultEnvelope:
        # Annotated Any rather than inferred: dict(...) infers dict[str, object],
        # which loses the per-field types when splatted into AuditFiltersResult
        # and makes mypy reject every int/float/list argument.
        defaults: dict[str, Any] = dict(
            simple_total=5,
            covered=3,
            not_covered=2,
            percentage=40.0,
            missing_samples=[],
        )
        defaults.update(kwargs)
        return ResultEnvelope(
            status="success",
            payload=AuditFiltersResult(**defaults),
        )

    def test_producer_prints_totals(self):
        envelope = self._make_envelope()
        buf = io.StringIO()
        with redirect_stdout(buf):
            AuditFiltersProducer(preview_missing=False).produce(envelope)
        output = buf.getvalue()
        self.assertIn("5", output)
        self.assertIn("3", output)
        self.assertIn("2", output)
        self.assertIn("40.0", output)

    def test_producer_preview_missing_false_no_examples_printed(self):
        envelope = self._make_envelope(missing_samples=[("L1", "z@z.com")])
        buf = io.StringIO()
        with redirect_stdout(buf):
            AuditFiltersProducer(preview_missing=False).produce(envelope)
        self.assertNotIn("z@z.com", buf.getvalue())

    def test_producer_preview_missing_true_prints_samples(self):
        envelope = self._make_envelope(
            not_covered=1,
            missing_samples=[("L1", "z@z.com")],
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            AuditFiltersProducer(preview_missing=True).produce(envelope)
        output = buf.getvalue()
        self.assertIn("L1", output)
        self.assertIn("z@z.com", output)

    def test_producer_preview_missing_true_empty_samples_no_section(self):
        # preview_missing=True but no missing — section header must not appear
        envelope = self._make_envelope(missing_samples=[])
        buf = io.StringIO()
        with redirect_stdout(buf):
            AuditFiltersProducer(preview_missing=True).produce(envelope)
        self.assertNotIn("Missing examples", buf.getvalue())
