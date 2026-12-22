"""Tests for the config_cli pipeline: optimize filters and audit filters."""

import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase

from core.pipeline import ResultEnvelope
from mail.config_cli.pipeline_audit import (
    AuditFiltersProcessor,
    AuditFiltersProducer,
    # Audit filters
    AuditFiltersRequest,
    AuditFiltersRequestConsumer,
    AuditFiltersResult,
)
from mail.config_cli.pipeline_derive import (
    MergedGroup,
    OptimizeFiltersProcessor,
    OptimizeFiltersProducer,
    # Optimize filters
    OptimizeFiltersRequest,
    OptimizeFiltersRequestConsumer,
    OptimizeFiltersResult,
)
from tests.fixtures import test_path


class OptimizeFiltersTests(TestCase):
    """Tests for optimize filters pipeline."""

    def test_optimize_filters_consumer_returns_request(self):
        """OptimizeFiltersRequestConsumer returns the request."""
        request = OptimizeFiltersRequest(in_path="in.yaml", out_path="out.yaml")
        consumer = OptimizeFiltersRequestConsumer(request)
        self.assertEqual(request, consumer.consume())

    def test_optimize_filters_processor_merges_rules(self):
        """OptimizeFiltersProcessor merges rules with same destination."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            # Three rules going to same label - should merge
            in_path.write_text("""filters:
  - match:
      from: a@example.com
    action:
      add: [Label1]
  - match:
      from: b@example.com
    action:
      add: [Label1]
  - match:
      from: c@example.com
    action:
      add: [Label1]
  - match:
      from: x@example.com
    action:
      add: [Label2]
""")
            out_path = Path(tmpdir) / "optimized.yaml"

            request = OptimizeFiltersRequest(
                in_path=str(in_path),
                out_path=str(out_path),
                merge_threshold=2,
            )
            result = OptimizeFiltersProcessor().process(request)

            self.assertTrue(result.ok())
            self.assertEqual(4, result.payload.original_count)
            # 3 merged into 1 + 1 passthrough = 2
            self.assertEqual(2, result.payload.optimized_count)
            self.assertEqual(1, len(result.payload.merged_groups))
            self.assertEqual("Label1", result.payload.merged_groups[0].destination)
            self.assertEqual(3, result.payload.merged_groups[0].rules_merged)

    def test_optimize_filters_processor_empty_filters(self):
        """OptimizeFiltersProcessor handles empty filters list."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "empty.yaml"
            in_path.write_text("filters: []\n")

            out_path = Path(tmpdir) / "out.yaml"

            request = OptimizeFiltersRequest(
                in_path=str(in_path),
                out_path=str(out_path),
            )
            result = OptimizeFiltersProcessor().process(request)

            self.assertTrue(result.ok())
            self.assertEqual(0, result.payload.original_count)
            self.assertEqual(0, result.payload.optimized_count)

    def test_optimize_filters_producer_output(self):
        """OptimizeFiltersProducer prints results."""
        result = ResultEnvelope(
            status="success",
            payload=OptimizeFiltersResult(
                out_path=test_path("optimized.yaml"),
                original_count=10,
                optimized_count=5,
                merged_groups=[
                    MergedGroup(destination="Label", rules_merged=3, unique_from_terms=3)
                ],
            ),
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            OptimizeFiltersProducer(preview=False).produce(result)
        output = buf.getvalue()
        self.assertIn("Original=10", output)
        self.assertIn("Optimized=5", output)

    def test_optimize_filters_producer_preview_mode(self):
        """OptimizeFiltersProducer shows merged groups in preview mode."""
        result = ResultEnvelope(
            status="success",
            payload=OptimizeFiltersResult(
                out_path=test_path("optimized.yaml"),
                original_count=10,
                optimized_count=5,
                merged_groups=[
                    MergedGroup(destination="Label", rules_merged=3, unique_from_terms=3)
                ],
            ),
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            OptimizeFiltersProducer(preview=True).produce(result)
        output = buf.getvalue()
        self.assertIn("Merged groups", output)
        self.assertIn("Label", output)
        self.assertIn("merged 3 rules", output)


class AuditFiltersTests(TestCase):
    """Tests for audit filters pipeline."""

    def test_audit_filters_consumer_returns_request(self):
        """AuditFiltersRequestConsumer returns the request."""
        request = AuditFiltersRequest(in_path="in.yaml", export_path="export.yaml")
        consumer = AuditFiltersRequestConsumer(request)
        self.assertEqual(request, consumer.consume())

    def test_audit_filters_processor_calculates_coverage(self):
        """AuditFiltersProcessor calculates filter coverage."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Unified filters
            unified_path = Path(tmpdir) / "unified.yaml"
            unified_path.write_text("""filters:
  - match:
      from: known@example.com
    action:
      add: [Label1]
""")
            # Exported filters (from Gmail)
            export_path = Path(tmpdir) / "export.yaml"
            export_path.write_text("""filters:
  - match:
      from: known@example.com
    action:
      add: [Label1]
  - match:
      from: unknown@other.com
    action:
      add: [Label2]
""")
            request = AuditFiltersRequest(
                in_path=str(unified_path),
                export_path=str(export_path),
            )
            result = AuditFiltersProcessor().process(request)

            self.assertTrue(result.ok())
            self.assertEqual(2, result.payload.simple_total)
            self.assertEqual(1, result.payload.covered)
            self.assertEqual(1, result.payload.not_covered)

    def test_audit_filters_producer_output(self):
        """AuditFiltersProducer prints audit results."""
        result = ResultEnvelope(
            status="success",
            payload=AuditFiltersResult(
                simple_total=100,
                covered=90,
                not_covered=10,
                percentage=10.0,
                missing_samples=[("Label", "missing@example.com")],
            ),
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            AuditFiltersProducer(preview_missing=False).produce(result)
        output = buf.getvalue()
        self.assertIn("Simple Gmail rules: 100", output)
        self.assertIn("Covered by unified: 90", output)
        self.assertIn("Not unified: 10", output)

    def test_audit_filters_producer_preview_missing(self):
        """AuditFiltersProducer shows missing samples in preview mode."""
        result = ResultEnvelope(
            status="success",
            payload=AuditFiltersResult(
                simple_total=100,
                covered=90,
                not_covered=10,
                percentage=10.0,
                missing_samples=[("Label", "missing@example.com")],
            ),
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            AuditFiltersProducer(preview_missing=True).produce(result)
        output = buf.getvalue()
        self.assertIn("Missing examples", output)
        self.assertIn("missing@example.com", output)
