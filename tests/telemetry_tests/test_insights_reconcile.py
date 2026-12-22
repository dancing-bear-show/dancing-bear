"""Tests for telemetry.insights blame/compare reconciliation against billed
transcripts, build_tool_stats, and the Rich-free import guarantee."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import unittest
from datetime import timedelta
from pathlib import Path

from telemetry.insights import blame_rows, compare_rows
from telemetry.tool_stats import build_tool_stats
from tests.telemetry_tests.insights_helpers import DAYS, SINCE, by_key, grep_evt, tool_evt
from tests.telemetry_tests.shared_fixtures import (
    BASH_RULES,
    TempProjectsDirMixin,
    _write_jsonl,
    make_assistant_record,
    make_tool_use_block,
)
from tests.telemetry_tests.test_transcript_billed_sessions import (
    NOW,
    PROJECT,
    block_turn_records,
    iso,
    three_tool_blocks,
)

SRC_DIR = Path(__file__).resolve().parents[2] / "src"


class TestBlameCompareReconcile(TempProjectsDirMixin, unittest.TestCase):
    def test_blame_by_tool_total_equals_compare_api_cost(self):
        records = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=three_tool_blocks(),
        )
        _write_jsonl(self.project_dir(PROJECT), "sess-a.jsonl", records)
        _write_jsonl(self.project_dir(PROJECT), "sess-b.jsonl", records)  # resumed copy
        sessions = self.provider.get_billed_sessions(since=NOW - timedelta(days=2 * DAYS))
        blame_total = sum(r.cost for r in blame_rows(sessions, BASH_RULES, "tool", SINCE))
        current = by_key(compare_rows(sessions, "period", NOW, DAYS))["current"]
        self.assertGreater(current.cost, 0.0)
        self.assertAlmostEqual(blame_total, current.cost)

    def test_text_only_billed_call_counts_in_compare_but_not_in_blame(self):
        tool_turn = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=three_tool_blocks(),
        )
        text_turn = [
            make_assistant_record(
                session_id="sess-a",
                timestamp=iso(NOW - timedelta(days=1)),
                message_id="msg-2",
                request_id="req-2",
            )
        ]
        _write_jsonl(self.project_dir(PROJECT), "sess-a.jsonl", tool_turn + text_turn)
        sessions = self.provider.get_billed_sessions(since=NOW - timedelta(days=2 * DAYS))
        blame_total = sum(r.cost for r in blame_rows(sessions, BASH_RULES, "tool", SINCE))
        current = by_key(compare_rows(sessions, "period", NOW, DAYS))["current"]
        self.assertEqual(current.calls, 2)
        self.assertGreater(current.cost, blame_total)
        self.assertGreater(blame_total, 0.0)

    def test_blame_by_workflow_over_real_transcript_labels_stage_cost(self):
        blocks = [
            make_tool_use_block("Bash", "w1", {"command": "./bin/workflow run workflows/foo.yaml"}),
            make_tool_use_block("Read", "w2", {"file_path": "/a"}),
        ]
        records = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=blocks,
        )
        _write_jsonl(self.project_dir(PROJECT), "sess-a.jsonl", records)
        sessions = self.provider.get_billed_sessions(since=SINCE)
        rows = by_key(blame_rows(sessions, BASH_RULES, "workflow", SINCE))
        self.assertEqual(set(rows), {"foo"})
        self.assertEqual(rows["foo"].calls, 2)


class TestBuildToolStats(unittest.TestCase):
    def test_counts_costs_and_waste_split(self):
        grep = grep_evt(cost=0.3)
        grep.classification = "avoidable"
        review = tool_evt("Bash", {"command": "x"}, cost=0.2)
        review.classification = "review"
        plain = tool_evt("Bash", {"command": "y"}, cost=0.1)
        plain.classification = "productive"
        stats = build_tool_stats([grep, review, plain])
        bash = stats["Bash"]
        self.assertEqual((bash.count, bash.avoidable_count, bash.review_count), (3, 1, 1))
        self.assertAlmostEqual(bash.cost, 0.6)
        self.assertAlmostEqual(bash.avoidable_cost, 0.3)
        self.assertAlmostEqual(bash.review_cost, 0.2)

    def test_missing_cost_counts_as_zero_and_empty_name_is_unknown(self):
        evt = tool_evt("", None)
        evt.cost_usd = None
        evt.classification = "avoidable"
        stats = build_tool_stats([evt])
        self.assertEqual(list(stats), ["unknown"])
        self.assertEqual((stats["unknown"].count, stats["unknown"].avoidable_count), (1, 1))
        self.assertEqual(stats["unknown"].avoidable_cost, 0.0)

    def test_no_events_gives_empty_mapping(self):
        self.assertEqual(build_tool_stats([]), {})


class TestRichFreeImports(unittest.TestCase):
    """The new modules must import with rich and textual unavailable."""

    def _run(self, body: str) -> subprocess.CompletedProcess:
        code = "import sys\nsys.modules['rich'] = None\nsys.modules['textual'] = None\n" + body
        # Pin the child to this checkout's src so a foreign PYTHONPATH cannot supply telemetry.
        env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
        return subprocess.run(  # nosec B603 - fixed argv, no shell, interpreter is sys.executable
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )

    def test_insights_modules_import_without_rich_or_tui(self):
        proc = self._run(
            "import telemetry.insights, telemetry._cli_insights\n"
            "assert 'telemetry.tui' not in sys.modules, 'tui imported'\n"
            "print('ok')\n"
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_child_imports_this_checkouts_telemetry(self):
        proc = self._run("import telemetry.insights\nprint(telemetry.insights.__file__)\n")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertTrue(proc.stdout.strip().startswith(str(SRC_DIR)), msg=proc.stdout)

    def test_blocking_rich_really_blocks_it(self):
        proc = self._run("import rich\n")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ModuleNotFoundError", proc.stderr)


if __name__ == "__main__":
    unittest.main()
