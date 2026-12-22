"""Tests for the config_cli pipeline: derive labels and the derive-to-rule-action seam."""

import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase

from core.pipeline import ResultEnvelope
from mail.config_cli.pipeline_derive import (
    DeriveFiltersProcessor,
    DeriveFiltersRequest,
    DeriveLabelsProcessor,
    DeriveLabelsProducer,
    # Derive labels
    DeriveLabelsRequest,
    DeriveLabelsRequestConsumer,
    DeriveLabelsResult,
)
from tests.fixtures import test_path


class DeriveLabelsTests(TestCase):
    """Tests for derive labels pipeline."""

    def test_derive_labels_consumer_returns_request(self):
        """DeriveLabelsRequestConsumer returns the request."""
        request = DeriveLabelsRequest(in_path="in.yaml", out_gmail="g.yaml", out_outlook="o.yaml")
        consumer = DeriveLabelsRequestConsumer(request)
        self.assertEqual(request, consumer.consume())

    def test_derive_labels_processor_creates_files(self):
        """DeriveLabelsProcessor creates gmail and outlook label files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "labels.yaml"
            in_path.write_text("labels:\n  - name: Test\n    color: red\n")

            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            request = DeriveLabelsRequest(
                in_path=str(in_path),
                out_gmail=str(out_gmail),
                out_outlook=str(out_outlook),
            )
            result = DeriveLabelsProcessor().process(request)

            self.assertTrue(result.ok())
            self.assertEqual(1, result.payload.labels_count)
            self.assertTrue(out_gmail.exists())
            self.assertTrue(out_outlook.exists())

    def test_derive_labels_processor_empty_labels(self):
        """DeriveLabelsProcessor handles empty labels list."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "empty.yaml"
            in_path.write_text("labels: []\n")

            out_gmail = Path(tmpdir) / "g.yaml"
            out_outlook = Path(tmpdir) / "o.yaml"

            request = DeriveLabelsRequest(
                in_path=str(in_path),
                out_gmail=str(out_gmail),
                out_outlook=str(out_outlook),
            )
            result = DeriveLabelsProcessor().process(request)

            self.assertTrue(result.ok())
            self.assertEqual(0, result.payload.labels_count)

    def test_derive_labels_producer_output(self):
        """DeriveLabelsProducer prints paths."""
        result = ResultEnvelope(
            status="success",
            payload=DeriveLabelsResult(
                gmail_path=test_path("gmail.yaml"),
                outlook_path=test_path("outlook.yaml"),
                labels_count=5,
            ),
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            DeriveLabelsProducer().produce(result)
        output = buf.getvalue()
        self.assertIn("gmail:", output)
        self.assertIn("outlook:", output)


class DeriveToRuleActionSeamTests(TestCase):
    """End-to-end seam tests: derive step output fed into the rule-action builder.

    These tests cover the boundary between the derive pipeline and the Outlook
    rule/sweep processors.  Each module was individually correct:

    - The derive tests confirmed that keepInInbox suppresses moveToFolder in the
      derived YAML and that the keepInInbox marker is stripped from the output.
    - The rule-action tests confirmed that _build_rule_action honours move_to_folders.

    Neither set of tests covered the seam — whether the derived output, after
    stripping the marker, still resulted in no folder move at the plan/sweep stage.
    The answer was: it did NOT, because _build_rule_action fell through to the
    ``elif ctx.move_to_folders and add_labs`` branch and re-derived a folder.

    This class is the test that would have caught the original bug.
    """

    def _derive_outlook(self, tmpdir: str, yaml_text: str) -> list[dict]:
        """Run the derive processor and return the derived Outlook filter list."""
        import yaml

        in_path = Path(tmpdir) / "filters.yaml"
        in_path.write_text(yaml_text)
        out_gmail = Path(tmpdir) / "gmail.yaml"
        out_outlook = Path(tmpdir) / "outlook.yaml"

        result = DeriveFiltersProcessor().process(
            DeriveFiltersRequest(
                in_path=str(in_path),
                out_gmail=str(out_gmail),
                out_outlook=str(out_outlook),
                outlook_move_to_folders=True,
            )
        )
        self.assertTrue(result.ok(), "derive step failed")
        return yaml.safe_load(out_outlook.read_text())["filters"]

    def test_keep_in_inbox_rule_produces_no_folder_move_in_rule_action(self):
        """keepInInbox rule: derive → _build_rule_action produces addLabelIds, no moveToFolderId.

        This is the regression test for the bug.  move_to_folders is True (the
        CLI default), so without the noMoveToFolder guard the builder fires the
        ``elif ctx.move_to_folders and add_labs`` branch and re-derives a folder
        from the first add label — moving the mail out of the inbox.
        """
        from unittest.mock import MagicMock

        from mail.outlook.processors_rules_helpers import RuleContext, _build_rule_action

        with tempfile.TemporaryDirectory() as tmpdir:
            filters = self._derive_outlook(
                tmpdir,
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      add: [Tech/Grafana]\n"
                "      keepInInbox: true\n",
            )

            client = MagicMock()
            ctx = RuleContext(
                client=client,
                name_to_id={"Tech/Grafana": "label-id-grafana"},
                folder_map={"Tech/Grafana": "folder-id-grafana"},
                move_to_folders=True,
            )

            rule_action = _build_rule_action(filters[0]["action"], ctx)

            # The rule must NOT move mail to a folder.
            self.assertNotIn(
                "moveToFolderId",
                rule_action,
                "keepInInbox rule must not produce moveToFolderId (inbox move regression)",
            )
            client.ensure_folder_path.assert_not_called()
            # The rule must categorise with label IDs.
            self.assertIn("addLabelIds", rule_action)

    def test_normal_rule_still_gets_folder_in_rule_action(self):
        """Normal rule (no keepInInbox): derive → _build_rule_action still produces moveToFolderId.

        Contrast test: the fix must not disable folder derivation for every rule.
        """
        from unittest.mock import MagicMock

        from mail.outlook.processors_rules_helpers import RuleContext, _build_rule_action

        with tempfile.TemporaryDirectory() as tmpdir:
            filters = self._derive_outlook(
                tmpdir,
                "filters:\n"
                "  - match:\n"
                "      from: nintendo.net\n"
                "    action:\n"
                "      add: [Tech/Nintendo]\n",
            )

            client = MagicMock()
            client.ensure_folder_path.return_value = "folder-id-nintendo"
            ctx = RuleContext(
                client=client,
                name_to_id={},
                folder_map={},
                move_to_folders=True,
            )

            rule_action = _build_rule_action(filters[0]["action"], ctx)

            self.assertIn("moveToFolderId", rule_action)
            self.assertNotIn("addLabelIds", rule_action)

    def test_mixed_rules_seam_both_paths_correct(self):
        """One keepInInbox rule and one normal rule: each takes its correct path.

        This is the definitive end-to-end regression test.  Both rules go through
        the same derive step and the same _build_rule_action call; one must stay
        in the inbox and one must be moved to a folder.
        """
        from unittest.mock import MagicMock

        from mail.outlook.processors_rules_helpers import RuleContext, _build_rule_action

        with tempfile.TemporaryDirectory() as tmpdir:
            filters = self._derive_outlook(
                tmpdir,
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      add: [Tech/Grafana]\n"
                "      keepInInbox: true\n"
                "  - match:\n"
                "      from: nintendo.net\n"
                "    action:\n"
                "      add: [Tech/Nintendo]\n",
            )
            self.assertEqual(2, len(filters), "expected 2 derived filters")

            client = MagicMock()
            client.ensure_folder_path.return_value = "folder-id-nintendo"
            ctx = RuleContext(
                client=client,
                name_to_id={"Tech/Grafana": "label-id-grafana"},
                folder_map={},
                move_to_folders=True,
            )

            grafana_action = _build_rule_action(
                next(f["action"] for f in filters if "grafana" in str(f.get("match", {}))),
                ctx,
            )
            nintendo_action = _build_rule_action(
                next(f["action"] for f in filters if "nintendo" in str(f.get("match", {}))),
                ctx,
            )

            # keepInInbox rule: categorise only, no move.
            self.assertNotIn("moveToFolderId", grafana_action)
            self.assertIn("addLabelIds", grafana_action)

            # Normal rule: folder move.
            self.assertIn("moveToFolderId", nintendo_action)
            self.assertNotIn("addLabelIds", nintendo_action)
