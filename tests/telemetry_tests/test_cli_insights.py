"""End-to-end tests for `telemetry blame`, `tips` and `compare`.

Every run points --projects-dir at a synthetic temp tree and --rules at a real
temp YAML file; the clock is frozen by patching ``telemetry._cli_insights.now_utc``
(the name where it is used). Nothing reads ~/.claude or ~/.telemetry-transcripts.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import tempfile
import unittest
import unittest.mock as mock
from datetime import timedelta
from pathlib import Path

import yaml

from core.cli_errors import ExitCode
from telemetry.agentic import build_agentic_capsule
from telemetry.cli_sessions import main
from telemetry.insights import BlameRow, CompareRow, TipRow
from tests.fixtures import capture_stderr, capture_stdout, temp_yaml_file
from tests.telemetry_tests.shared_fixtures import (
    TempProjectsDirMixin,
    _write_jsonl,
    make_tool_use_block,
)
from tests.telemetry_tests.test_transcript_billed_sessions import (
    NOW,
    PROJECT,
    block_turn_records,
)

RULES = {
    "avoidable": {
        "bash-as-grep": {"enabled": True, "patterns": [r"grep\b"], "exclude": []},
        "bash-as-read": {"enabled": True, "patterns": [r"\bcat\b"], "exclude": []},
    },
    # Defaults hide tips costing under a cent; these fixtures cost less.
    "tip_filters": {"exclude_blame_patterns": [], "min_cost_impact": 0.0},
}


def field_names(row_type: type) -> list[str]:
    return [f.name for f in dataclasses.fields(row_type)]


class _CliCase(TempProjectsDirMixin, unittest.TestCase):
    def setUp(self) -> None:  # NOSONAR - required unittest lifecycle method name
        super().setUp()
        self.rules_path = self.enterContext(temp_yaml_file(RULES))
        clock = mock.patch("telemetry._cli_insights.now_utc", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def write_usage(self) -> None:
        """Previous-window Edit call, then two current calls (3 tools + 1 tool)."""
        records = (
            block_turn_records(
                session_id="sess-a",
                at=NOW - timedelta(days=10),
                message_id="msg-old",
                request_id="req-old",
                blocks=[make_tool_use_block("Edit", "e1", {"file_path": "/a"})],
            )
            + block_turn_records(
                session_id="sess-a",
                at=NOW - timedelta(hours=2),
                message_id="msg-cat",
                request_id="req-cat",
                blocks=[make_tool_use_block("Bash", "c1", {"command": "cat README.md"})],
                output_tokens=10,
            )
            + block_turn_records(
                session_id="sess-a",
                at=NOW - timedelta(hours=1),
                message_id="msg-grep",
                request_id="req-grep",
                blocks=[
                    make_tool_use_block("Bash", "g1", {"command": "grep -r foo ."}),
                    make_tool_use_block("Bash", "g2", {"command": "grep -r bar ."}),
                    make_tool_use_block("Read", "g3", {"file_path": "/a"}),
                ],
                output_tokens=1000,
            )
        )
        _write_jsonl(self.project_dir(PROJECT), "sess-a.jsonl", records)

    def run_cli(self, argv: list[str], *, with_rules: bool = True) -> tuple[int, str, str]:
        full = [*argv, "--projects-dir", str(self.projects_dir)]
        # compare takes no --rules (design.json); only blame/tips do
        if with_rules and argv[0] != "compare":
            full += ["--rules", self.rules_path]
        with capture_stdout() as out, capture_stderr() as err:
            rc = main(full)
        return rc, out.getvalue(), err.getvalue()

    def run_json(self, argv: list[str], **kwargs: bool) -> list[dict]:
        rc, out, err = self.run_cli([*argv, "--format", "json"], **kwargs)
        self.assertEqual(rc, 0, msg=err)
        return json.loads(out)


class TestBlameCommand(_CliCase):
    def test_by_tool_json_rows(self):
        self.write_usage()
        rows = {r["key"]: r for r in self.run_json(["blame"])}
        self.assertEqual(set(rows), {"Bash", "Read"})
        self.assertEqual(list(rows["Bash"]), field_names(BlameRow))
        self.assertEqual(rows["Bash"]["calls"], 3)
        self.assertEqual(rows["Bash"]["avoidable_calls"], 3)
        self.assertEqual(rows["Read"]["calls"], 1)

    def test_pre_window_call_only_appears_with_wider_window(self):
        self.write_usage()
        self.assertNotIn("Edit", {r["key"] for r in self.run_json(["blame"])})
        wide = {r["key"] for r in self.run_json(["blame", "--days", "30"])}
        self.assertIn("Edit", wide)

    def test_by_repo_and_workflow(self):
        self.write_usage()
        repo = self.run_json(["blame", "--by", "repo"])
        self.assertEqual([r["key"] for r in repo], ["/Users/me/project"])
        self.assertEqual(repo[0]["calls"], 4)
        workflow = self.run_json(["blame", "--by", "workflow"])
        self.assertEqual([r["key"] for r in workflow], ["(none)"])

    def test_empty_projects_dir_prints_empty_json_and_message(self):
        rc, out, err = self.run_cli(["blame", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [])
        self.assertIn("No tool calls found.", err)

    def test_days_must_be_positive(self):
        rc, out, err = self.run_cli(["blame", "--days", "0"])
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("--days must be > 0", err)

    def test_negative_days_rejected(self):
        rc, _, err = self.run_cli(["blame", "--days=-3"])
        self.assertNotEqual(rc, 0)
        self.assertIn("--days must be > 0", err)

    def test_missing_explicit_rules_file_is_an_error(self):
        self.write_usage()
        full = [
            "blame",
            "--projects-dir",
            str(self.projects_dir),
            "--rules",
            "/nonexistent/rules.yaml",
        ]
        with capture_stdout() as out, capture_stderr() as err:
            rc = main(full)
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("rules file not found", err.getvalue())

    def test_rules_path_failures_exit_not_found(self):
        self.write_usage()
        for label, rules in (
            ("missing", "/nonexistent/rules.yaml"),
            ("directory", "."),
            ("empty", ""),
        ):
            with self.subTest(case=label):
                rc, out, err = self.run_cli(["blame", "--rules", rules], with_rules=False)
                self.assertEqual(rc, int(ExitCode.NOT_FOUND))
                self.assertEqual(out, "")
                self.assertIn("rules file not found", err)

    def test_tilde_rules_path_is_expanded_for_load(self):
        self.write_usage()
        home = self.enterContext(tempfile.TemporaryDirectory())
        Path(home, "rules.yaml").write_text(yaml.safe_dump(RULES))
        with mock.patch.dict(os.environ, {"HOME": home}):
            rows = self.run_json(["blame", "--rules", "~/rules.yaml"], with_rules=False)
        bash = {r["key"]: r for r in rows}["Bash"]
        # Custom rules mark the cat/grep calls avoidable; DEFAULT_RULES would not.
        self.assertEqual(bash["avoidable_calls"], 3)

    def test_by_outside_choices_exits_2(self):
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
            main(["blame", "--by", "model", "--projects-dir", str(self.projects_dir)])
        self.assertEqual(ctx.exception.code, 2)


class TestTipsCommand(_CliCase):
    def test_tips_json_rows_ranked_by_cost(self):
        self.write_usage()
        rows = self.run_json(["tips"])
        self.assertEqual([list(r) for r in rows], [field_names(TipRow)] * 2)
        self.assertEqual([r["waste_reason"] for r in rows], ["bash-as-grep", "bash-as-read"])
        self.assertEqual(rows[0]["count"], 2)
        self.assertEqual(rows[0]["severity"], "avoidable")

    def test_limit_caps_rows(self):
        self.write_usage()
        rows = self.run_json(["tips", "--limit", "1"])
        self.assertEqual([r["waste_reason"] for r in rows], ["bash-as-grep"])

    def test_empty_projects_dir_prints_empty_json_and_message(self):
        rc, out, err = self.run_cli(["tips", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [])
        self.assertIn("No tips found.", err)

    def test_limit_must_be_positive(self):
        rc, _, err = self.run_cli(["tips", "--limit", "0"])
        self.assertNotEqual(rc, 0)
        self.assertIn("--limit must be > 0", err)

    def test_days_must_be_positive(self):
        rc, _, err = self.run_cli(["tips", "--days", "0"])
        self.assertNotEqual(rc, 0)
        self.assertIn("--days must be > 0", err)

    def test_missing_explicit_rules_file_is_an_error(self):
        rc, out, err = self.run_cli(
            ["tips", "--rules", "/nonexistent/rules.yaml"], with_rules=False
        )
        self.assertEqual(rc, int(ExitCode.NOT_FOUND))
        self.assertEqual(out, "")
        self.assertIn("rules file not found", err)

    def test_directory_rules_path_is_not_found_not_a_crash(self):
        rc, _, err = self.run_cli(["tips", "--rules", "."], with_rules=False)
        self.assertEqual(rc, int(ExitCode.NOT_FOUND))
        self.assertIn("rules file not found", err)


class TestCompareCommand(_CliCase):
    def test_period_rows(self):
        self.write_usage()
        rows = self.run_json(["compare"])
        self.assertEqual([r["key"] for r in rows], ["previous", "current", "delta"])
        self.assertEqual(list(rows[0]), field_names(CompareRow))
        previous, current, delta = rows
        self.assertEqual((previous["calls"], current["calls"], delta["calls"]), (1, 2, 1))
        self.assertGreater(current["cost"], previous["cost"])
        self.assertAlmostEqual(delta["cost"], current["cost"] - previous["cost"])

    def test_model_rows_cover_only_current_window(self):
        self.write_usage()
        rows = self.run_json(["compare", "--by", "model"])
        self.assertEqual([(r["key"], r["calls"]) for r in rows], [("claude-sonnet-4-6", 2)])

    def test_empty_projects_dir_by_model_prints_empty_json_and_message(self):
        rc, out, err = self.run_cli(["compare", "--by", "model", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [])
        self.assertIn("No usage found.", err)

    def test_empty_projects_dir_by_period_reports_zero_rows(self):
        rows = self.run_json(["compare"])
        self.assertEqual([r["key"] for r in rows], ["previous", "current", "delta"])
        self.assertEqual([r["calls"] for r in rows], [0, 0, 0])

    def test_days_must_be_positive(self):
        rc, _, err = self.run_cli(["compare", "--days", "0"])
        self.assertNotEqual(rc, 0)
        self.assertIn("--days must be > 0", err)

    def test_by_outside_choices_exits_2(self):
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
            main(["compare", "--by", "tool", "--projects-dir", str(self.projects_dir)])
        self.assertEqual(ctx.exception.code, 2)


class TestRegistration(unittest.TestCase):
    def _help(self, argv: list[str]) -> str:
        with capture_stdout() as out, self.assertRaises(SystemExit) as ctx:
            main(argv)
        self.assertEqual(ctx.exception.code, 0)
        return out.getvalue()

    def test_otel_compare_help_names_its_real_invocation(self):
        from telemetry.otel.cli.compare import main as otel_compare

        with capture_stdout() as out, self.assertRaises(SystemExit):
            otel_compare(["--help"])
        self.assertIn("usage: telemetry otel compare", out.getvalue())

    def test_top_level_compare_is_distinct_from_otel_compare(self):
        text = self._help(["compare", "--help"])
        self.assertIn("usage: telemetry compare", text)
        self.assertIn("--by", text)
        self.assertNotIn("session_a", text)

    def test_text_capsule_lists_new_commands(self):
        capsule = build_agentic_capsule()
        for cmd in ("blame", "tips", "compare"):
            self.assertIn(f"./bin/telemetry {cmd}", capsule)

    def test_agentic_json_schema_includes_new_commands_with_choices(self):
        with capture_stdout() as out:
            rc = main(["--agentic", "--agentic-format", "json"])
        self.assertEqual(rc, 0)
        subs = {s["name"]: s for s in json.loads(out.getvalue())["subcommands"]}
        for cmd in ("blame", "tips", "compare"):
            self.assertIn(cmd, subs)
        by_choices = {
            name: next(o["choices"] for o in subs[name]["options"] if o["name"] == "by")
            for name in ("blame", "compare")
        }
        self.assertEqual(by_choices["blame"], ["tool", "repo", "workflow"])
        self.assertEqual(by_choices["compare"], ["period", "model"])


class TestDefaultRulesLocation(_CliCase):
    """Without --rules the rules come from ``~/.telemetry-transcripts/rules.yaml``.

    ``Path.home`` is redirected to a temp dir so the real home is never read.
    """

    def test_no_rules_file_at_default_location_uses_default_rules(self):
        self.write_usage()
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.object(Path, "home", return_value=Path(home)):
                rows = self.run_json(["blame"], with_rules=False)
            self.assertFalse((Path(home) / ".telemetry-transcripts").exists())
        avoidable = {r["key"]: r["avoidable_calls"] for r in rows}
        self.assertEqual(avoidable, {"Bash": 3, "Read": 0})

    def test_default_location_rules_file_is_honoured(self):
        self.write_usage()
        with tempfile.TemporaryDirectory() as home:
            rules_dir = Path(home) / ".telemetry-transcripts"
            rules_dir.mkdir()
            override = {"avoidable": {"bash-as-grep": {"enabled": False}}}
            (rules_dir / "rules.yaml").write_text(yaml.safe_dump(override))
            with mock.patch.object(Path, "home", return_value=Path(home)):
                rows = self.run_json(["blame"], with_rules=False)
        avoidable = {r["key"]: r["avoidable_calls"] for r in rows}
        self.assertEqual(avoidable, {"Bash": 1, "Read": 0})

    def tip_reasons(self, override: dict | None) -> list[str]:
        self.write_usage()
        with tempfile.TemporaryDirectory() as home:
            if override is not None:
                rules_dir = Path(home) / ".telemetry-transcripts"
                rules_dir.mkdir()
                (rules_dir / "rules.yaml").write_text(yaml.safe_dump(override))
            with mock.patch.object(Path, "home", return_value=Path(home)):
                rc, out, err = self.run_cli(["tips", "--format", "json"], with_rules=False)
        self.assertEqual(rc, 0, msg=err)
        return [t["waste_reason"] for t in json.loads(out)]

    def test_tips_without_rules_file_use_default_rules(self):
        self.assertIn("bash-as-grep", self.tip_reasons(None))

    def test_tips_honour_default_location_rules_file(self):
        override = {"avoidable": {"bash-as-grep": {"enabled": False}}}
        self.assertNotIn("bash-as-grep", self.tip_reasons(override))


if __name__ == "__main__":
    unittest.main()
