"""Tests for mail/outlook/producers.py: rules list, export, plan, delete and sweep producers."""

import unittest
from io import StringIO

from core.pipeline import ResultEnvelope
from mail.outlook.processors_rules import (
    OutlookRulesExportResult,
    OutlookRulesListResult,
)
from mail.outlook.processors_rules_plan import OutlookRulesPlanResult
from mail.outlook.processors_rules_sweep import (
    OutlookRulesDeleteResult,
    OutlookRulesSweepResult,
)
from mail.outlook.producers import (
    OutlookRulesDeleteProducer,
    OutlookRulesExportProducer,
    OutlookRulesListProducer,
    OutlookRulesPlanProducer,
    OutlookRulesSweepProducer,
)
from tests.fixtures import capture_stdout, test_path
from tests.mail_tests.outlook.producers_helpers import _writer


class TestOutlookRulesListProducer(unittest.TestCase):
    """Tests for OutlookRulesListProducer."""

    def test_success_with_rules(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesListResult(
                rules=[
                    {
                        "id": "rule-1",
                        "criteria": {"from": "sender@example.com"},
                        "action": {"addLabelIds": ["cat-1"]},
                    }
                ],
                id_to_name={"cat-1": "Work"},
                folder_path_rev={},
            ),
        )
        producer = OutlookRulesListProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("rule-1", buf.getvalue())
        self.assertIn("sender@example.com", buf.getvalue())
        self.assertIn("Work", buf.getvalue())

    def test_success_empty_rules(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesListResult(rules=[], id_to_name={}, folder_path_rev={}),
        )
        producer = OutlookRulesListProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("No Inbox rules found", buf.getvalue())

    def test_rule_with_forward_and_move(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesListResult(
                rules=[
                    {
                        "id": "rule-2",
                        "criteria": {"subject": "Newsletter"},
                        "action": {
                            "forward": "archive@example.com",
                            "moveToFolderId": "folder-123",
                        },
                    }
                ],
                id_to_name={},
                folder_path_rev={"folder-123": "Archive/Newsletters"},
            ),
        )
        producer = OutlookRulesListProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("forward=archive@example.com", buf.getvalue())
        self.assertIn("moveToFolder=Archive/Newsletters", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to list rules."),
            ("error key", {"error": "API failure"}, "API failure"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookRulesListProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out, msg=f"no Error: prefix in {out!r}")
                self.assertIn(expected, out)
                # ensure no double prefix
                self.assertNotIn("Error: Error:", out)

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookRulesListProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookRulesListResult(rules=[], id_to_name={}, folder_path_rev={}),
            )
        )
        self.assertNotIn("Failed to list rules", buf.getvalue())

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookRulesListProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to list rules.", buf.getvalue())


class TestOutlookRulesExportProducer(unittest.TestCase):
    """Tests for OutlookRulesExportProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesExportResult(count=5, out_path=test_path("rules.yaml")),
        )
        producer = OutlookRulesExportProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Exported 5 rules", buf.getvalue())
        self.assertIn(test_path("rules.yaml"), buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to export rules."),
            ("error key", {"error": "Write failed"}, "Write failed"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookRulesExportProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookRulesExportProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to export rules.", buf.getvalue())


class TestOutlookRulesPlanProducer(unittest.TestCase):
    """Tests for OutlookRulesPlanProducer."""

    def test_success_with_items(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesPlanResult(
                would_create=2,
                plan_items=["Would create: rule1", "Would create: rule2"],
            ),
        )
        producer = OutlookRulesPlanProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Would create: rule1", buf.getvalue())
        self.assertIn("create=2", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to plan rules."),
            ("error key", {"error": "Network error"}, "Network error"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookRulesPlanProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookRulesPlanProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to plan rules.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookRulesPlanProducer(writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookRulesPlanResult(would_create=0, plan_items=[]),
            )
        )
        self.assertNotIn("Failed to plan rules", buf.getvalue())


class TestOutlookRulesDeleteProducer(unittest.TestCase):
    """Tests for OutlookRulesDeleteProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesDeleteResult(rule_id="rule-xyz"),
        )
        producer = OutlookRulesDeleteProducer()

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Deleted Outlook rule", buf.getvalue())
        self.assertIn("rule-xyz", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to delete Outlook rule."),
            ("error key", {"error": "Rule not found"}, "Rule not found"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookRulesDeleteProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookRulesDeleteProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to delete Outlook rule.", buf.getvalue())


class TestOutlookRulesSweepProducer(unittest.TestCase):
    """Tests for OutlookRulesSweepProducer."""

    def test_success(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesSweepResult(moved=15),
        )
        producer = OutlookRulesSweepProducer(dry_run=False)

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("Sweep summary: moved=15", buf.getvalue())

    def test_dry_run(self):
        result = ResultEnvelope(
            status="success",
            payload=OutlookRulesSweepResult(moved=10),
        )
        producer = OutlookRulesSweepProducer(dry_run=True)

        with capture_stdout() as buf:
            producer.produce(result)

        self.assertIn("[dry-run]", buf.getvalue())
        self.assertIn("move=10", buf.getvalue())

    def test_error_cases(self):
        cases = [
            ("no diagnostics", {}, "Failed to sweep."),
            ("error key", {"error": "Sweep failed"}, "Sweep failed"),
        ]
        for label, diag, expected in cases:
            with self.subTest(label):
                buf = StringIO()
                producer = OutlookRulesSweepProducer(writer=_writer(buf))
                producer.produce(ResultEnvelope(status="error", payload=None, diagnostics=diag))
                out = buf.getvalue()
                self.assertIn("Error:", out)
                self.assertIn(expected, out)
                self.assertNotIn("Error: Error:", out)

    def test_payload_none_uses_fallback(self):
        buf = StringIO()
        producer = OutlookRulesSweepProducer(writer=_writer(buf))
        producer.produce(ResultEnvelope(status="success", payload=None))
        self.assertIn("Failed to sweep.", buf.getvalue())

    def test_success_no_failure_text(self):
        buf = StringIO()
        producer = OutlookRulesSweepProducer(dry_run=False, writer=_writer(buf))
        producer.produce(
            ResultEnvelope(
                status="success",
                payload=OutlookRulesSweepResult(moved=0),
            )
        )
        self.assertNotIn("Failed to sweep", buf.getvalue())
