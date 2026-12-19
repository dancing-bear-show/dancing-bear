"""Tests for telemetry.insights (blame/tips/compare rows) and build_tool_stats."""

from __future__ import annotations

import itertools
import os
import shlex
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import unittest
import unittest.mock as mock
from datetime import timedelta
from pathlib import Path

from telemetry.classify import ClassifyEngine
from telemetry.insights import (
    BLAME_DIMENSIONS,
    COMPARE_DIMENSIONS,
    MISSING_KEY,
    BlameRow,
    CompareRow,
    TipRow,
    _keys_by_workflow,
    annotate_sessions,
    blame_rows,
    compare_rows,
    repo_key,
    tip_rows,
    workflow_name,
)
from telemetry.models import SessionEvent
from telemetry.providers.transcript import BilledSession
from telemetry.tips import TipsEngine
from telemetry.tool_stats import build_tool_stats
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

DAYS = 7
SINCE = NOW - timedelta(days=DAYS)
MAIN_PATH = "/Users/me/project"
SRC_DIR = Path(__file__).resolve().parents[2] / "src"
_SEQ = itertools.count(1)


def tool_evt(
    name: str | None,
    tool_input: dict | None = None,
    *,
    cost: float = 0.1,
    age: timedelta = timedelta(days=1),
    session_id: str = "s1",
) -> SessionEvent:
    return SessionEvent(
        timestamp=NOW - age,
        event_type="tool_use",
        sequence=next(_SEQ),
        session_id=session_id,
        tool_name=name,
        tool_input=tool_input,
        cost_usd=cost,
    )


def api_evt(
    *,
    cost: float = 1.0,
    model: str | None = "claude-sonnet-4-6",
    age: timedelta = timedelta(days=1),
    input_tokens: int = 100,
    output_tokens: int = 10,
    cache_read: int = 5,
    cache_creation: int = 2,
) -> SessionEvent:
    return SessionEvent(
        timestamp=NOW - age,
        event_type="api_request",
        sequence=next(_SEQ),
        session_id="s1",
        model=model,
        cost_usd=cost,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_creation_tokens=cache_creation,
    )


def session(
    events: list[SessionEvent],
    *,
    billed: list[SessionEvent] | None = None,
    project_path: str = MAIN_PATH,
    session_id: str = "s1",
) -> BilledSession:
    return BilledSession(
        session_id=session_id,
        project_path=project_path,
        events=events,
        billed_events=list(events) if billed is None else billed,
    )


def by_key(rows: list) -> dict:
    return {r.key: r for r in rows}


def grep_evt(**kwargs) -> SessionEvent:
    return tool_evt("Bash", {"command": "grep -r foo ."}, **kwargs)


class TestDimensionConstants(unittest.TestCase):
    def test_dimension_sets(self):
        self.assertEqual(BLAME_DIMENSIONS, ("tool", "repo", "workflow"))
        self.assertEqual(COMPARE_DIMENSIONS, ("period", "model"))
        self.assertEqual(MISSING_KEY, "(none)")


class TestWorkflowName(unittest.TestCase):
    def test_skill_args_with_space_separated_flag(self):
        evt = tool_evt("Skill", {"skill": "workflow", "args": "--workflow foo.yaml"})
        self.assertEqual(workflow_name(evt), "foo")

    def test_skill_args_with_equals_flag(self):
        evt = tool_evt("Skill", {"args": "--workflow=foo"})
        self.assertEqual(workflow_name(evt), "foo")

    def test_skill_label_is_path_stem(self):
        evt = tool_evt("Skill", {"args": "--workflow workflows/bar.yaml --params k=v"})
        self.assertEqual(workflow_name(evt), "bar")

    def test_bash_workflow_run(self):
        evt = tool_evt("Bash", {"command": "./bin/workflow run workflows/foo.yaml"})
        self.assertEqual(workflow_name(evt), "foo")

    def test_bash_workflow_run_with_params(self):
        evt = tool_evt("Bash", {"command": "./bin/workflow run workflows/foo.yaml --params a=b"})
        self.assertEqual(workflow_name(evt), "foo")

    def test_events_naming_no_workflow_return_none(self):
        for evt in (
            tool_evt("Skill", {"skill": "commit", "args": "-m fix"}),
            tool_evt("Bash", {"command": "ls -la"}),
            tool_evt("Bash", {"command": "./bin/workflow list"}),
            tool_evt("Read", {"file_path": "/a"}),
            tool_evt("Bash", None),
            tool_evt("Skill", {"args": 5}),
        ):
            with self.subTest(tool=evt.tool_name, tool_input=evt.tool_input):
                self.assertIsNone(workflow_name(evt))

    def test_unbalanced_quote_in_bash_command_returns_none(self):
        evt = tool_evt("Bash", {"command": 'echo "unterminated ./bin/workflow run x.yaml'})
        self.assertIsNone(workflow_name(evt))

    def test_bash_workflow_run_flag_forms(self):
        for command in (
            "./bin/workflow run -- workflows/foo.yaml",
            "./bin/workflow run --params a=b workflows/foo.yaml",
            "./bin/workflow run --params a=b --params c=d workflows/foo.yaml --execute",
            "./bin/workflow run --execute --run-id r1 --format json workflows/foo.yaml",
            "./bin/workflow run -f json workflows/foo.yaml",
            "./bin/workflow run --workspace /tmp/w -- workflows/foo.yaml",
            "cd /repo && ./bin/workflow run workflows/foo.yaml",
            "FOO=1 workflow run workflows/foo.yaml; echo done",
        ):
            with self.subTest(command=command):
                self.assertEqual(workflow_name(tool_evt("Bash", {"command": command})), "foo")

    def test_flag_value_is_not_taken_as_the_workflow(self):
        evt = tool_evt("Bash", {"command": "./bin/workflow run --params a=b"})
        self.assertIsNone(workflow_name(evt))

    def test_workflow_text_that_is_not_a_command_is_not_a_workflow(self):
        for command in (
            "echo workflow run foo",
            "grep 'workflow run foo.yaml' notes.md",
            "echo hi | cat ./bin/workflow run foo.yaml",
            "./bin/workflow list run foo",
        ):
            with self.subTest(command=command):
                self.assertIsNone(workflow_name(tool_evt("Bash", {"command": command})))

    def test_unparseable_workflow_call_does_not_inherit_previous_label(self):
        first = tool_evt("Bash", {"command": "./bin/workflow run workflows/alpha.yaml"})
        broken = tool_evt("Bash", {"command": 'echo "oops && ./bin/workflow run beta.yaml'})
        after = tool_evt("Read", {"file_path": "/a"})
        rows = blame_rows([session([first, broken, after])], BASH_RULES, "workflow", SINCE)
        self.assertEqual(by_key(rows)["alpha"].calls, 1)
        self.assertEqual(by_key(rows)[MISSING_KEY].calls, 2)

    def test_workflow_call_with_unknown_target_does_not_inherit_previous_label(self):
        events = [
            tool_evt("Bash", {"command": "./bin/workflow run workflows/alpha.yaml"}),
            tool_evt("Bash", {"command": "./bin/workflow run $WF"}),
            tool_evt("Bash", {"command": "ls"}),
        ]
        keyed = _keys_by_workflow(session(events), SINCE)
        self.assertEqual([k for k, _ in keyed], ["alpha", MISSING_KEY, MISSING_KEY])

    def test_unparseable_unrelated_command_keeps_previous_label(self):
        first = tool_evt("Bash", {"command": "./bin/workflow run workflows/alpha.yaml"})
        broken = tool_evt("Bash", {"command": 'echo "unterminated'})
        rows = blame_rows([session([first, broken])], BASH_RULES, "workflow", SINCE)
        self.assertEqual(by_key(rows)["alpha"].calls, 2)

    def _labels_after(self, broken_command: str, tool: str = "Bash", key: str = "command") -> dict:
        first = tool_evt("Bash", {"command": "./bin/workflow run workflows/alpha.yaml"})
        broken = tool_evt(tool, {key: broken_command})
        return by_key(blame_rows([session([first, broken])], BASH_RULES, "workflow", SINCE))

    def test_untokenisable_text_merely_mentioning_workflow_keeps_label(self):
        for command in (
            "cat <<'EOF'\nthe workflow's design\nEOF",
            "cat <<'EOF'\nworkflows don't run\nEOF",
            "echo it's in workflows/foo.yaml",
        ):
            with self.subTest(command=command):
                rows = self._labels_after(command)
                self.assertEqual(rows["alpha"].calls, 2)
                self.assertNotIn(MISSING_KEY, rows)

    def test_untokenisable_workflow_invocation_still_resets_label(self):
        for command in (
            './bin/workflow run "x.yaml',
            'workflow --verbose run "x.yaml',
            'sudo workflow run "x.yaml',
        ):
            with self.subTest(command=command):
                rows = self._labels_after(command)
                self.assertEqual(rows["alpha"].calls, 1)
                self.assertEqual(rows[MISSING_KEY].calls, 1)

    def test_untokenisable_skill_workflow_flag_resets_label(self):
        rows = self._labels_after('--workflow "x', tool="Skill", key="args")
        self.assertEqual(rows[MISSING_KEY].calls, 1)

    def test_untokenisable_skill_text_without_flag_keeps_label(self):
        rows = self._labels_after("the workflow's plan", tool="Skill", key="args")
        self.assertEqual(rows["alpha"].calls, 2)

    def test_tokenisable_prose_mentioning_workflow_run_keeps_label(self):
        for command in (
            "git commit -m 'docs: explain workflow run semantics'",
            'echo "workflow run x"',
        ):
            with self.subTest(command=command):
                rows = self._labels_after(command)
                self.assertEqual(rows["alpha"].calls, 2)
                self.assertNotIn(MISSING_KEY, rows)

    def test_tokenisable_unresolved_workflow_run_resets_label(self):
        for command in ("sudo workflow run $WF", "bash -c 'workflow run $WF'"):
            with self.subTest(command=command):
                rows = self._labels_after(command)
                self.assertEqual(rows["alpha"].calls, 1)
                self.assertEqual(rows[MISSING_KEY].calls, 1)

    def test_unparseable_bin_workflow_run_resets_label(self):
        rows = self._labels_after('./bin/workflow run "x')
        self.assertEqual(rows["alpha"].calls, 1)
        self.assertEqual(rows[MISSING_KEY].calls, 1)

    def test_skill_workflow_flag_without_value_resets_label(self):
        for args in ("--workflow", "--workflow="):
            with self.subTest(args=args):
                rows = self._labels_after(args, tool="Skill", key="args")
                self.assertEqual(rows["alpha"].calls, 1)
                self.assertEqual(rows[MISSING_KEY].calls, 1)

    def _skill_label(self, args: str) -> str | None:
        return workflow_name(tool_evt("Skill", {"skill": "workflow", "args": args}))

    def test_skill_positional_yaml_is_labelled(self):
        self.assertEqual(self._skill_label("workflows/foo.yaml --execute"), "foo")
        self.assertEqual(self._skill_label("workflows/foo.yml"), "foo")
        self.assertEqual(self._skill_label("--params a=b workflows/foo.yaml"), "foo")
        self.assertEqual(self._skill_label("workflows/foo.yaml --params a=b"), "foo")

    def test_skill_non_yaml_first_positional_is_not_a_label(self):
        for args in (
            "list",
            "--execute list workflows/foo.yaml",
            "--params workflows/foo.yaml",
            "",
        ):
            with self.subTest(args=args):
                self.assertIsNone(self._skill_label(args))

    def test_skill_workflow_flag_wins_over_positional(self):
        self.assertEqual(self._skill_label("workflows/foo.yaml --workflow bar.yaml"), "bar")

    def test_skill_positional_with_shell_variable_resets_label(self):
        rows = self._labels_after("$DIR/foo.yaml", tool="Skill", key="args")
        self.assertEqual(rows["alpha"].calls, 1)
        self.assertEqual(rows[MISSING_KEY].calls, 1)

    def _bash_label(self, command: str) -> str | None:
        return workflow_name(tool_evt("Bash", {"command": command}))

    def test_wrapped_workflow_run_is_detected(self):
        for command in (
            "sudo workflow run x.yaml",
            "sudo -u root workflow run x.yaml",
            "timeout 5 workflow run x.yaml",
            "timeout --foreground -s KILL 5 ./bin/workflow run x.yaml",
            "env FOO=1 workflow run x.yaml",
            "env -u HOME FOO=1 workflow run x.yaml",
            "nohup ./bin/workflow run x.yaml &",
            "time ./bin/workflow run x.yaml",
            "nice -n 5 workflow run x.yaml",
            "uv run workflow run x.yaml",
            "uv run --with yaml workflow run x.yaml",
            "sudo nohup timeout 9 env A=b ./bin/workflow run x.yaml",
            "/usr/bin/env workflow run x.yaml",
            "bash -c 'workflow run x.yaml'",
            'sh -c "cd /r && ./bin/workflow run x.yaml"',
            "sudo bash -lc 'workflow run x.yaml'",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._bash_label(command), "x")

    def test_global_flags_between_workflow_and_run_are_skipped(self):
        for command in (
            "workflow --verbose run x.yaml",
            "./bin/workflow --agentic-format json run x.yaml",
            "workflow -h --agentic run x.yaml",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._bash_label(command), "x")

    def test_wrapper_text_that_is_not_a_wrapped_workflow_is_none(self):
        for command in (
            "echo sudo workflow run x",
            "timeout 5 cat workflow.log",
            "timeout 5 workflow list run x",
            "sudo",
            "timeout 5",
            "uv pip workflow run x.yaml",
            "uv",
            "bash -c",
            "bash -c 'echo \"x'",
            "bash -c 'echo workflow run x'",
            "bash script.sh workflow run x",
            "workflow --verbose",
            "workflow --verbose list run x",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self._bash_label(command))

    def test_empty_token_is_a_positional_not_a_separator(self):
        self.assertEqual(self._bash_label('workflow run "" x.yaml'), "x")
        self.assertEqual(self._bash_label('workflow run --params "" x.yaml'), "x")
        self.assertIsNone(self._bash_label('workflow run ""'))

    def test_shell_variable_target_is_unknown(self):
        for command in (
            "workflow run $WF",
            "workflow run ${DIR}/x.yaml",
            "workflow run $WF x.yaml",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self._bash_label(command))

    def test_untokenisable_prose_with_apostrophe_keeps_label(self):
        for command in (
            "echo don't workflow run x",
            "cat <<'EOF'\ndon't forget: workflow run x is slow\nEOF",
            "bash -c 'echo hi' <<EOF\ndon't workflow run x\nEOF",
            "echo it's; echo workflow run x",
        ):
            with self.subTest(command=command):
                rows = self._labels_after(command)
                self.assertEqual(rows["alpha"].calls, 2)
                self.assertNotIn(MISSING_KEY, rows)

    def test_untokenisable_command_word_run_resets_label(self):
        for command in (
            './bin/workflow run "x',
            "echo it's; ./bin/workflow run x.yaml",
            "bash <<EOF\necho don't\n./bin/workflow run a.yaml\nEOF",
        ):
            with self.subTest(command=command):
                rows = self._labels_after(command)
                self.assertEqual(rows["alpha"].calls, 1)
                self.assertEqual(rows[MISSING_KEY].calls, 1)

    def test_shell_fed_heredoc_body_is_parsed_as_commands(self):
        for command in (
            "bash <<EOF\n./bin/workflow run workflows/a.yaml\nEOF",
            "cd /r && sh <<-'EOF'\n\t./bin/workflow run workflows/a.yaml\n\tEOF",
            "sudo zsh <<EOF\necho hi\n./bin/workflow run workflows/a.yaml\nEOF\necho done",
            "bash <<EOF\n./bin/workflow run workflows/a.yaml",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._bash_label(command), "a")

    def test_data_heredoc_and_here_string_are_not_commands(self):
        for command in (
            "cat <<EOF\n./bin/workflow run workflows/a.yaml\nEOF",
            "bash <<<'./bin/workflow run workflows/a.yaml'",
            "bash -c 'echo hi' <<EOF\n./bin/workflow run workflows/a.yaml\nEOF",
            "<<EOF\n./bin/workflow run workflows/a.yaml\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self._bash_label(command))

    def test_line_continuation_is_joined_before_tokenising(self):
        for command in (
            "./bin/workflow run \\\n  workflows/foo.yaml --params a=b",
            "./bin/workflow \\\n run workflows/foo.yaml",
            "./bin/workflow run workflows/foo.yaml \\\r\n  --params a=b",
            "cd /r && \\\n./bin/workflow run workflows/foo.yaml",
            "bash -c './bin/workflow run \\\nworkflows/foo.yaml'",
            "./bin/workflow run \\\n  \"it's.yaml",
        ):
            with self.subTest(command=command):
                expected = None if "it's" in command else "foo"
                self.assertEqual(self._bash_label(command), expected)

    def test_newline_is_whitespace_in_skill_args(self):
        for args, expected in (
            ("--workflow\nfoo", "foo"),
            ("--execute\nworkflows/foo.yaml", "foo"),
            ("\nworkflows/foo.yaml\n--execute", "foo"),
            ("--workflow=foo\n--execute", "foo"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self._skill_label(args), expected)

    def test_heredoc_terminator_is_any_shell_word(self):
        data = "cat <<{opener}\n./bin/workflow run a.yaml\n{closer}\n"
        for opener, closer in (
            ("'COMMIT-MSG'", "COMMIT-MSG"),
            ("\\EOF", "EOF"),
            ("'END MSG'", "END MSG"),
            ('"a.b"', "a.b"),
            ("-'X-1'", "X-1"),
            ("EOF2", "EOF2"),
        ):
            with self.subTest(opener=opener):
                self.assertIsNone(self._bash_label(data.format(opener=opener, closer=closer)))
        self.assertIsNone(self._bash_label("cat <<-'EOF'\n\t./bin/workflow run a.yaml\n\tEOF\n"))

    def test_heredoc_body_closes_only_on_exact_terminator(self):
        text = "cat <<'END MSG'\nEND\n END MSG\n./bin/workflow run a.yaml\nEND MSG\n./bin/workflow run b.yaml"
        self.assertEqual(self._bash_label(text), "b")
        self.assertIsNone(self._bash_label("cat <<EOF\r\n./bin/workflow run a.yaml\r\nEOF\r\n"))

    def test_shell_fed_heredoc_with_hyphenated_terminator_is_parsed(self):
        for command in (
            "bash <<'RUN-IT'\n./bin/workflow run workflows/a.yaml\nRUN-IT",
            "bash <<\\RUN.IT\n./bin/workflow run workflows/a.yaml\nRUN.IT\n",
            "sh <<'A B'\n./bin/workflow run workflows/a.yaml\nA B\n",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._bash_label(command), "a")

    def test_arithmetic_shift_is_not_a_heredoc(self):
        self.assertEqual(self._bash_label("echo $((1<<2))\n./bin/workflow run a.yaml"), "a")

    def test_deeply_nested_shell_fed_heredocs_are_capped(self):
        def nest(levels: int) -> str:
            text = "./bin/workflow run workflows/a.yaml"
            for k in range(levels):
                text = f"bash <<E{k}\n{text}\nE{k}"
            return text

        self.assertEqual(self._bash_label(nest(8)), "a")
        self.assertIsNone(self._bash_label(nest(20)))
        self.assertIsNone(self._bash_label(nest(600)))

    def test_deeply_nested_bash_c_is_capped(self):
        def nest(levels: int) -> str:
            text = "./bin/workflow run workflows/a.yaml"
            for _ in range(levels):
                text = "bash -c " + shlex.quote(text)
            return text

        self.assertEqual(self._bash_label(nest(8)), "a")
        self.assertIsNone(self._bash_label(nest(12)))
        # Real quoting grows exponentially; an endless chain proves the cap itself.
        with mock.patch("telemetry.insights._shell_script", return_value="bash -c x"):
            self.assertIsNone(self._bash_label("bash -c x"))

    def test_skill_workflow_value_that_is_a_flag_resets_label(self):
        for args in ("--workflow --execute", "--workflow=--execute", "--workflow $WF"):
            with self.subTest(args=args):
                self.assertIsNone(self._skill_label(args))
                rows = self._labels_after(args, tool="Skill", key="args")
                self.assertEqual(rows["alpha"].calls, 1)
                self.assertEqual(rows[MISSING_KEY].calls, 1)

    def test_backtick_target_is_unknown(self):
        for command in ("workflow run `ls`", "workflow run x`ls`.yaml", "workflow run $(ls)"):
            with self.subTest(command=command):
                self.assertIsNone(self._bash_label(command))
                rows = self._labels_after(command)
                self.assertEqual(rows[MISSING_KEY].calls, 1)
        self.assertIsNone(self._skill_label("`ls`.yaml"))

    def test_skill_positional_extension_and_value_flags(self):
        for args in (
            "workflows/foo.YML",
            "workflows/foo.YAML --execute",
            "--run-id r1 workflows/foo.yaml",
            "--workspace /tmp/w workflows/foo.yaml",
            "-f json workflows/foo.yaml",
            "'workflows/my foo.yaml' --execute",
        ):
            with self.subTest(args=args):
                expected = "my foo" if "my foo" in args else "foo"
                self.assertEqual(self._skill_label(args), expected)

    def test_bash_target_with_spaces_and_uppercase_suffix(self):
        self.assertEqual(self._bash_label("workflow run 'workflows/my foo.YML'"), "my foo")
        self.assertEqual(self._bash_label("workflow run --run-id r1 -f json x.yaml"), "x")

    def test_unquoted_newline_separates_commands(self):
        self.assertEqual(self._bash_label("echo hi\n./bin/workflow run x.yaml"), "x")
        self.assertIsNone(self._bash_label('echo "a\n./bin/workflow run x.yaml"'))

    def test_leading_and_trailing_operators_do_not_hide_the_command(self):
        self.assertEqual(self._bash_label("; workflow run x.yaml;"), "x")
        self.assertEqual(self._bash_label("echo hi;; workflow run x.yaml"), "x")


class TestRepoKey(unittest.TestCase):
    def test_worktree_path_folds_into_parent_repo(self):
        self.assertEqual(repo_key("/Users/me/project//claude/worktrees/wt1"), MAIN_PATH)

    def test_plain_path_is_unchanged(self):
        self.assertEqual(repo_key(MAIN_PATH), MAIN_PATH)


class TestAnnotateSessions(unittest.TestCase):
    RULES = {
        "avoidable": {
            "redundant-read": {"enabled": True, "window_seconds": 60, "lookback_events": 1}
        }
    }

    def _read(self, secs: int) -> SessionEvent:
        evt = tool_evt("Read", {"file_path": "/a"})
        evt.timestamp = NOW - timedelta(hours=1) + timedelta(seconds=secs)
        return evt

    def _api(self, secs: int) -> SessionEvent:
        evt = api_evt()
        evt.timestamp = NOW - timedelta(hours=1) + timedelta(seconds=secs)
        return evt

    def test_classifies_on_full_events_including_deduped_api_request(self):
        first, between, second = self._read(0), self._api(10), self._read(20)
        sess = session([first, between, second], billed=[first, second])
        annotate_sessions([sess], self.RULES)
        # The api_request sits inside the 1-event lookback, as in `telemetry summary`.
        reference = [self._read(0), self._api(10), self._read(20)]
        ClassifyEngine(self.RULES).classify(reference)
        self.assertEqual(second.classification, reference[2].classification)
        self.assertNotEqual(second.classification, "avoidable")

    def test_without_intervening_event_second_read_is_redundant(self):
        first, second = self._read(0), self._read(20)
        sess = session([first, second])
        annotate_sessions([sess], self.RULES)
        self.assertEqual(second.classification, "avoidable")
        self.assertEqual(second.waste_reason, "redundant-read")

    def test_annotations_are_visible_through_billed_events(self):
        grep = grep_evt()
        sess = session([grep, api_evt()], billed=[grep])
        annotate_sessions([sess], BASH_RULES)
        self.assertEqual(sess.billed_events[0].classification, "avoidable")
        self.assertEqual(sess.events[0].blame_target.level, "session")


class TestBlameRows(unittest.TestCase):
    def test_by_tool_aggregates_calls_cost_and_waste(self):
        events = [
            grep_evt(cost=0.3),
            tool_evt("Bash", {"command": "pytest"}, cost=0.1),
            tool_evt("Read", {"file_path": "/a"}, cost=0.2),
            tool_evt("", None, cost=0.05),
        ]
        rows = blame_rows([session(events)], BASH_RULES, "tool", SINCE)
        self.assertEqual([r.key for r in rows], ["Bash", "Read", MISSING_KEY])
        bash = by_key(rows)["Bash"]
        self.assertIsInstance(bash, BlameRow)
        self.assertEqual((bash.calls, bash.avoidable_calls, bash.review_calls), (2, 1, 0))
        self.assertAlmostEqual(bash.cost, 0.4)
        self.assertAlmostEqual(bash.avoidable_cost, 0.3)
        self.assertAlmostEqual(bash.review_cost, 0.0)

    def test_pre_window_tool_use_is_excluded(self):
        events = [
            tool_evt("Read", {"file_path": "/a"}, age=timedelta(days=1)),
            tool_evt("Edit", {"file_path": "/a"}, age=timedelta(days=30)),
        ]
        rows = blame_rows([session(events)], BASH_RULES, "tool", SINCE)
        self.assertEqual([r.key for r in rows], ["Read"])
        wider = blame_rows([session(events)], BASH_RULES, "tool", NOW - timedelta(days=60))
        self.assertEqual({r.key for r in wider}, {"Read", "Edit"})

    def test_events_that_are_not_billed_are_not_counted(self):
        billed = tool_evt("Read", {"file_path": "/a"})
        duplicate = tool_evt("Read", {"file_path": "/a"})
        rows = blame_rows(
            [session([billed, duplicate], billed=[billed])], BASH_RULES, "tool", SINCE
        )
        self.assertEqual(by_key(rows)["Read"].calls, 1)

    def test_by_repo_folds_worktrees_into_parent_repo(self):
        sessions = [
            session([tool_evt("Read", {"file_path": "/a"}, session_id="a")], session_id="a"),
            session(
                [tool_evt("Read", {"file_path": "/a"}, session_id="b")],
                project_path=f"{MAIN_PATH}//claude/worktrees/wt1",
                session_id="b",
            ),
            session(
                [tool_evt("Read", {"file_path": "/a"}, session_id="c")],
                project_path=f"{MAIN_PATH}//claude/worktrees/wt2",
                session_id="c",
            ),
            session(
                [tool_evt("Read", {"file_path": "/a"}, session_id="d")],
                project_path="/Users/me/other",
                session_id="d",
            ),
        ]
        rows = by_key(blame_rows(sessions, BASH_RULES, "repo", SINCE))
        self.assertEqual(set(rows), {MAIN_PATH, "/Users/me/other"})
        self.assertEqual(rows[MAIN_PATH].calls, 3)
        self.assertEqual(rows["/Users/me/other"].calls, 1)

    def test_by_workflow_attributes_to_latest_named_workflow(self):
        events = [
            tool_evt("Read", {"file_path": "/a"}),
            tool_evt("Skill", {"skill": "workflow", "args": "--workflow a.yaml"}),
            tool_evt("Read", {"file_path": "/b"}),
            tool_evt("Bash", {"command": "ls -la"}),
            tool_evt("Bash", {"command": "./bin/workflow run workflows/b.yaml"}),
            tool_evt("Read", {"file_path": "/c"}),
        ]
        other = session([tool_evt("Read", {"file_path": "/z"}, session_id="s2")], session_id="s2")
        rows = by_key(blame_rows([session(events), other], BASH_RULES, "workflow", SINCE))
        self.assertEqual({k: r.calls for k, r in rows.items()}, {MISSING_KEY: 2, "a": 3, "b": 2})

    def test_by_workflow_without_any_name_is_all_missing_key(self):
        rows = blame_rows(
            [session([tool_evt("Read", {"file_path": "/a"})])], BASH_RULES, "workflow", SINCE
        )
        self.assertEqual([r.key for r in rows], [MISSING_KEY])

    def test_unknown_dimension_raises_value_error(self):
        with self.assertRaises(ValueError):
            blame_rows([session([tool_evt("Read")])], BASH_RULES, "model", SINCE)

    def test_no_sessions_gives_no_rows(self):
        self.assertEqual(blame_rows([], BASH_RULES, "tool", SINCE), [])


class TestTipRows(unittest.TestCase):
    def _events(self) -> list[SessionEvent]:
        return [
            grep_evt(cost=0.2),
            grep_evt(cost=0.2),
            grep_evt(cost=0.2),
            tool_evt("Bash", {"command": "cat README.md"}, cost=0.1),
        ]

    def test_tips_are_produced_after_annotation(self):
        rows = tip_rows([session(self._events())], BASH_RULES, SINCE, 5)
        self.assertEqual([r.waste_reason for r in rows], ["bash-as-grep", "bash-as-cat"])
        top = rows[0]
        self.assertIsInstance(top, TipRow)
        self.assertEqual(
            (top.severity, top.count, top.level, top.name), ("avoidable", 3, "session", "session")
        )
        self.assertAlmostEqual(top.cost_impact, 0.6)
        self.assertIn("bash-as-grep", top.message)
        self.assertTrue(top.fix_hint)

    def test_engine_alone_returns_nothing_without_annotation(self):
        events = self._events()
        self.assertEqual(TipsEngine(BASH_RULES).generate(events, max_tips=5), [])
        self.assertNotEqual(tip_rows([session(events)], BASH_RULES, SINCE, 5), [])

    def test_clean_events_give_no_tips(self):
        events = [tool_evt("Edit", {"file_path": "/a"}), tool_evt("Bash", {"command": "pytest"})]
        self.assertEqual(tip_rows([session(events)], BASH_RULES, SINCE, 5), [])

    def test_limit_caps_rows_keeping_highest_cost(self):
        rows = tip_rows([session(self._events())], BASH_RULES, SINCE, 1)
        self.assertEqual([r.waste_reason for r in rows], ["bash-as-grep"])

    def test_pre_window_events_are_excluded(self):
        events = [*self._events(), grep_evt(cost=5.0, age=timedelta(days=30))]
        top = tip_rows([session(events)], BASH_RULES, SINCE, 5)[0]
        self.assertEqual(top.count, 3)
        self.assertAlmostEqual(top.cost_impact, 0.6)

    def test_skill_in_effect_becomes_blame_level_and_name(self):
        events = [tool_evt("Skill", {"skill": "s2s:onboarding"}), grep_evt(cost=0.2)]
        [row] = tip_rows([session(events)], BASH_RULES, SINCE, 5)
        self.assertEqual((row.level, row.name), ("skill", "s2s:onboarding"))


class TestCompareRows(unittest.TestCase):
    def test_period_rows_split_on_event_timestamps(self):
        events = [
            api_evt(cost=1.0, age=timedelta(days=10), input_tokens=100),
            api_evt(cost=2.0, age=timedelta(days=1), input_tokens=300),
            api_evt(cost=9.0, age=timedelta(days=20), input_tokens=900),
        ]
        rows = compare_rows([session(events)], "period", NOW, DAYS)
        self.assertEqual([r.key for r in rows], ["previous", "current", "delta"])
        self.assertIsInstance(rows[0], CompareRow)
        prev, cur, delta = rows
        self.assertEqual((prev.calls, cur.calls, delta.calls), (1, 1, 0))
        self.assertEqual((prev.input_tokens, cur.input_tokens, delta.input_tokens), (100, 300, 200))
        self.assertAlmostEqual(delta.cost, 1.0)
        self.assertEqual(cur.cache_read_tokens, 5)
        self.assertEqual(cur.cache_creation_tokens, 2)
        self.assertEqual(cur.output_tokens, 10)

    def test_period_counts_events_of_session_that_started_before_window(self):
        events = [
            api_evt(cost=1.0, age=timedelta(days=20)),
            api_evt(cost=1.0, age=timedelta(days=10)),
            api_evt(cost=1.0, age=timedelta(days=1)),
        ]
        rows = by_key(compare_rows([session(events)], "period", NOW, DAYS))
        self.assertEqual((rows["previous"].calls, rows["current"].calls), (1, 1))

    def test_period_ignores_unbilled_copies_and_tool_events(self):
        billed, duplicate = api_evt(cost=1.0), api_evt(cost=1.0)
        tool = tool_evt("Read", {"file_path": "/a"}, cost=0.5)
        rows = by_key(
            compare_rows(
                [session([billed, duplicate, tool], billed=[billed, tool])], "period", NOW, DAYS
            )
        )
        self.assertEqual(rows["current"].calls, 1)
        self.assertAlmostEqual(rows["current"].cost, 1.0)

    def test_model_rows_sum_per_model_sorted_by_cost(self):
        events = [
            api_evt(cost=1.0, model="claude-haiku-4-5"),
            api_evt(cost=3.0, model="claude-opus-4-1"),
            api_evt(cost=1.5, model="claude-haiku-4-5"),
            api_evt(cost=99.0, model="claude-opus-4-1", age=timedelta(days=8)),
        ]
        rows = compare_rows([session(events)], "model", NOW, DAYS)
        self.assertEqual([r.key for r in rows], ["claude-opus-4-1", "claude-haiku-4-5"])
        self.assertAlmostEqual(rows[0].cost, 3.0)
        self.assertEqual(rows[1].calls, 2)
        self.assertAlmostEqual(rows[1].cost, 2.5)

    def test_empty_model_is_labelled_with_missing_key(self):
        rows = compare_rows([session([api_evt(model=""), api_evt(model=None)])], "model", NOW, DAYS)
        self.assertEqual([(r.key, r.calls) for r in rows], [(MISSING_KEY, 2)])

    def test_unknown_dimension_raises_value_error(self):
        with self.assertRaises(ValueError):
            compare_rows([session([api_evt()])], "tool", NOW, DAYS)

    def test_model_with_no_sessions_gives_no_rows(self):
        self.assertEqual(compare_rows([], "model", NOW, DAYS), [])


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
