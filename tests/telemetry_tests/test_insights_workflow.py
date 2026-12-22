"""Tests for telemetry.insights dimension constants and workflow_name /
_keys_by_workflow attribution (blame rows keyed by workflow)."""

from __future__ import annotations

import shlex
import unittest
import unittest.mock as mock

from telemetry.insights import (
    BLAME_DIMENSIONS,
    COMPARE_DIMENSIONS,
    MISSING_KEY,
    _keys_by_workflow,
    blame_rows,
    workflow_name,
)
from tests.telemetry_tests.insights_helpers import SINCE, by_key, session, tool_evt
from tests.telemetry_tests.shared_fixtures import BASH_RULES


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


if __name__ == "__main__":
    unittest.main()
