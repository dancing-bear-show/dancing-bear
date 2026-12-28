"""Tests for the shell-unbound-variable lint rule (workflow.linter_shell, workflow.shell_text).

Every rule has three kinds of test:

* a fire fixture excerpted from a real historical defect -- the commit it
  came from is named in each fixture's comment;
* near-miss fixtures that must NOT fire (quoted, validated, or prose);
* a teeth test: with only that rule's check stubbed out, the fire fixture
  lints clean with zero warnings, so no other check already covers it and
  the rule is what makes the defect visible.

The other rules' suites live in the sibling ``test_linter_shell_*.py``
modules; shared builders are in ``helpers/shell_lint.py``.
"""

from __future__ import annotations

import unittest

from tests.workflow_tests.helpers.shell_lint import _fenced, _RuleCase, _stage, _workflow
from workflow.linter_shell_stage import RULE_UNBOUND_VARIABLE

# ---------------------------------------------------------------------------
# shell-unbound-variable
# ---------------------------------------------------------------------------

# shared/pr-thread-resolve.yaml resolve-threads at 1e0ac137 (PR #400), found
# by Copilot on PR #404: THREAD_ID is expanded but never bound.
_UNBOUND = """
    Post the reply:

      GITHUB_TOKEN= gh api graphql -f query='
      mutation($threadId:ID!,$body:String!){
        addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$threadId, body:$body}){ comment{ id } }
      }' -F threadId="$THREAD_ID" -f body="$BODY"

    Build the body from the plan file:

      BODY=$(jq -r '.reply' "{workspace}/outputs/plan.json")
"""


class TestUnboundVariable(_RuleCase):
    rule = RULE_UNBOUND_VARIABLE

    def test_fires_on_historical_unbound_thread_id(self) -> None:
        hits = self.assert_fires(_workflow(_stage(_UNBOUND)))
        self.assertIn("$THREAD_ID", hits[0].message)

    def test_assignment_binds(self) -> None:
        bound = _UNBOUND + "\n  THREAD_ID=$(jq -r '.thread_id' \"{workspace}/outputs/plan.json\")\n"
        self.assert_silent(_workflow(_stage(bound)))

    def test_assignment_behind_a_prose_label_binds(self) -> None:
        # review-and-fix.yaml merge-fix-worktrees: `Bash tool: F=...` binds F.
        desc = 'Bash tool: F="{workspace}/outputs/x.json"\n           BRANCH="$(jq -er \'.branch\' "$F")"\n'
        self.assert_silent(_workflow(_stage(desc)))

    def test_for_and_read_bind(self) -> None:
        desc = 'Loop:\n\n  jq -r ".[]" f.json | while read -r ITEM; do echo "$ITEM"; done\n'
        self.assert_silent(_workflow(_stage(desc)))

    def test_fires_when_folded_scalar_collapses_fence_marker_onto_first_command(self) -> None:
        # PR #433 review: a YAML folded scalar (`description: >`) collapses a
        # fence's opening marker line and its first command onto one line
        # before shell rules ever see them -- "```bash" + a command becomes
        # one line starting "```bash <command>". _stage() places this
        # fixture in a real folded scalar (no blank lines), so PyYAML does
        # the actual folding; before the fix, _FENCE_RE could not match that
        # line and the whole fenced block -- including this unbound
        # reference -- was silently skipped by every shell rule.
        desc = '```bash echo "$UNBOUND_VAR"\n```\n'
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$UNBOUND_VAR", hits[0].message)

    def test_fires_when_folded_scalar_collapses_unlabelled_fence_marker(self) -> None:
        # PR #433 review (follow-up): an UNLABELLED fence folded onto one
        # line ("``` echo ...") has no language tag at all, but
        # _FENCE_OPEN_RE's lang-tag group is greedy and still captures the
        # first word of the body ("echo") as if it were one. _fence_is_shell
        # then rejected "echo" (not in _SHELL_FENCE_LANGS) and the whole
        # fenced block -- including this unbound reference -- was silently
        # dropped, the same failure mode as the labelled case above but for
        # a fence with no language tag whatsoever.
        desc = '``` echo "$UNBOUND_VAR"\n```\n'
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$UNBOUND_VAR", hits[0].message)

    def test_folded_real_language_tag_is_not_misread_as_unlabelled_shell(self) -> None:
        # PR #433 review (this fix): a REAL, non-shell language tag folded
        # onto one line ("```python python3 -c ...") has the exact same
        # shape as the unlabelled-fence case two tests above -- an
        # unrecognised tag with trailing text. Before this fix, both were
        # treated identically: the fence was reclassified as unlabelled
        # shell, its "tag" plus trailing text became the first body line
        # ("python python3 -c ..."), and "python3" (a strong command) made
        # is_command_line() call the whole thing shell. A genuine
        # python-labelled code block must stay silent, even though its
        # first body word after folding looks like a shell command.
        desc = '```python python3 -c "print($UNBOUND_VAR)"\n```\n'
        self.assert_silent(_workflow(_stage(desc)))

    def test_single_quoted_default_and_environment_are_silent(self) -> None:
        desc = (
            "Run:\n\n"
            "  jq -n '$FOO' --arg FOO x\n"
            '  echo "${UDID:-none}" "${CREDS_FILE:+set}" "$HOME" "$GITHUB_TOKEN"\n'
        )
        self.assert_silent(_workflow(_stage(desc)))

    def test_prose_mention_is_silent(self) -> None:
        self.assert_silent(
            _workflow(_stage("Compare the result against $THREAD_ID from the plan."))
        )

    def test_escaped_dollar_is_silent(self) -> None:
        # Copilot PR #433 r4099834621: echo "\$NAME" is a literal $NAME in
        # POSIX sh, not an expansion -- quote_context alone can't tell that.
        self.assert_silent(_workflow(_stage('Print it literally:\n\n  echo "\\$NAME"\n')))

    def test_unescaped_dollar_after_literal_backslash_still_fires(self) -> None:
        # A doubled backslash is an escaped backslash, so the following $ is a
        # real expansion again -- must not be swallowed by the escape check.
        hits = self.assert_fires(_workflow(_stage('Run:\n\n  echo "\\\\$THREAD_ID"\n')))
        self.assertIn("$THREAD_ID", hits[0].message)

    def test_assignment_in_another_stage_does_not_bind(self) -> None:
        yaml_text = _workflow(
            _stage("Bind it:\n\n  THREAD_ID=$(jq -r .id f.json)\n", name="a"),
            _stage(
                'Use it:\n\n  ./bin/github threads reply --thread "$THREAD_ID"\n',
                name="b",
                depends_on="[a]",
            ),
        )
        self.assertEqual([w.stage for w in self.assert_fires(yaml_text)], ["b"])

    def test_quoted_assignment_looking_literal_does_not_bind(self) -> None:
        # PR #433 review: an assignment-shaped literal inside a quoted string is
        # quoted text, not a binding -- FOO is never actually assigned, so a real
        # later $FOO expansion must still fire shell-unbound-variable.
        desc = 'Run:\n\n  echo "example FOO=literal"\n  echo "$FOO"\n'
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$FOO", hits[0].message)

    def test_unquoted_non_assignment_position_does_not_bind(self) -> None:
        # PR #433 review: NAME=value as an argument to another command (not
        # itself in assignment position) is not a binding -- the shell never
        # runs an assignment there, so a real later $FOO expansion must still
        # fire shell-unbound-variable, even though the token is unquoted.
        desc = 'Run:\n\n  echo FOO=literal\n  echo "$FOO"\n'
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$FOO", hits[0].message)

    def test_export_prefixed_assignment_binds(self) -> None:
        # export/local/declare are assignment keywords: the word right after
        # them is still a real binding even though it is not the first word
        # of the command.
        for keyword in ("export", "local", "declare"):
            with self.subTest(keyword=keyword):
                desc = f'Run:\n\n  {keyword} FOO=literal\n  echo "$FOO"\n'
                self.assert_silent(_workflow(_stage(desc)))

    def test_second_consecutive_assignment_word_binds(self) -> None:
        # Unlinked triage finding linter_shell.py:384: _is_assignment_position
        # only accepted the first word of a command or a word right after
        # export/local/declare, so a SECOND (or later) consecutive assignment
        # word before a command -- POSIX sh allows any number of them -- was
        # not recognised as a binding. BAR here is preceded by "one", the
        # value half of FOO=one, not by an assignment keyword or a command
        # boundary, so the old logic rejected it outright.
        desc = 'Run:\n\n  FOO=one BAR=two echo "$FOO $BAR"\n'
        self.assert_silent(_workflow(_stage(desc)))

    def test_third_consecutive_assignment_word_binds(self) -> None:
        # Sad-path companion at one more level of chaining, to confirm the
        # backward walk recurses rather than only handling exactly two.
        desc = 'Run:\n\n  FOO=one BAR=two BAZ=three echo "$BAZ"\n'
        self.assert_silent(_workflow(_stage(desc)))

    def test_value_looking_like_assignment_does_not_falsely_chain(self) -> None:
        # A command word that merely CONTAINS '=' in its first operand, after
        # a real assignment, must not be misread as a second assignment word:
        # only the assignment prefix before a real command's first word
        # matters, and unassigned use after the real command starts must
        # still fire.
        desc = 'Run:\n\n  FOO=one echo "a=b" "$BAR"\n'
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$BAR", hits[0].message)

    def test_has_teeth(self) -> None:
        self.assert_has_teeth(_workflow(_stage(_UNBOUND)))

    def test_expansion_in_shell_comment_is_silent(self) -> None:
        # Copilot "Previously missed" on PR #437: the shell never expands a
        # comment, so a $NAME there is not a use.
        self.assert_silent(_workflow(_stage("Run:\n\n  echo ok # document {host} and $UNBOUND\n")))

    def test_hash_inside_a_word_is_not_a_comment(self) -> None:
        for line in ("echo $FOO#bar", "echo a#b $FOO", 'echo "${#x}" "$FOO"'):
            with self.subTest(line=line):
                hits = self.assert_fires(_workflow(_stage(f"Run:\n\n  {line}\n")))
                self.assertIn("$FOO", hits[0].message)

    def test_apostrophe_in_comment_does_not_quote_later_lines(self) -> None:
        # Read raw, the ' in "don't" opened a single quote that ran to the
        # end of the segment and hid $FOO.
        desc = "```bash\n\necho ok # don't\n\necho $FOO\n\n```\n"
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$FOO", hits[0].message)

    def test_quoted_heredoc_body_does_not_spuriously_fire_unbound(self) -> None:
        # PR #433 review: a quoted-delimiter heredoc returned from
        # _absorb_heredoc_body without consuming its body lines, so
        # _line_segments revisited the body's `echo "$UNBOUND"` as its own
        # independent shell segment and this rule fired on it -- even though
        # a quoted heredoc body is inert data that never shell-expands.
        desc = "Write the file:\n\n  cat <<'EOF'\n  echo \"$UNBOUND\"\n  EOF\n"
        self.assert_silent(_workflow(_stage(desc)))

    def test_assignment_in_quoted_heredoc_body_does_not_bind(self) -> None:
        # PR #433 review (linter_shell.py:436): _assigned_names scanned the raw
        # description, so a FOO=literal line in a quoted heredoc body -- inert
        # data fed to cat -- counted as a binding and hid the unbound $FOO.
        desc = "Write it:\n\n  cat <<'EOF'\n  FOO=literal\n  EOF\n  echo \"$FOO\"\n"
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$FOO", hits[0].message)

    def test_assignment_in_heredoc_body_inside_a_fence_does_not_bind(self) -> None:
        # Same class, fenced: the fence keeps the body in the segment text, so
        # only parsing the heredoc as data keeps it out of the bindings. Blank
        # lines survive the folded scalar as single line breaks.
        desc = "```bash\n\ncat <<'EOF'\n\nFOO=literal\n\nEOF\n\necho \"$FOO\"\n\n```\n"
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$FOO", hits[0].message)

    def test_assignment_after_a_quoted_heredoc_still_binds(self) -> None:
        # Happy path: the same assignment as a real command after the heredoc
        # closes is a binding.
        desc = "Write it:\n\n  cat <<'EOF'\n  literal\n  EOF\n  FOO=literal\n  echo \"$FOO\"\n"
        self.assert_silent(_workflow(_stage(desc)))

    def test_expansion_in_quoted_heredoc_body_inside_a_fence_is_silent(self) -> None:
        # A quoted body never expands, fenced or not.
        desc = "```bash\n\ncat <<'EOF'\n\necho \"$NOT_EXPANDED\"\n\nEOF\n\n```\n"
        self.assert_silent(_workflow(_stage(desc)))

    def test_assignment_binds_after_an_apostrophe_in_prose(self) -> None:
        # Tree-wide sweep: the old whole-description quote scan read a prose
        # apostrophe as an opening quote, so every later assignment looked
        # quoted and bound nothing (qlty-complexity-sweep.yaml $PRE_SWEEP,
        # pr-thread-resolve.yaml $PLAN). Bindings now come from each parsed
        # segment, where prose quoting cannot reach.
        desc = 'Don\'t skip this.\n\n  PRIV=$(mktemp -d)\n  rm -rf "$PRIV"\n'
        self.assert_silent(_workflow(_stage(desc)))

    def test_read_as_an_argument_does_not_bind(self) -> None:
        # `read` binds only as the program word; `echo read FOO` prints.
        hits = self.assert_fires(_workflow(_stage('Run:\n\n  echo read FOO\n  echo "$FOO"\n')))
        self.assertIn("$FOO", hits[0].message)

    def test_unquoted_heredoc_body_still_fires_unbound(self) -> None:
        # Happy-path sibling: an UNQUOTED delimiter's body is live shell, so a
        # real unbound reference inside it must still fire -- confirms the fix
        # only stops the quoted body from being independently re-scanned, and
        # does not also silence the unquoted case round 5 already covers.
        desc = 'Write the file:\n\n  cat <<EOF\n  echo "$UNBOUND"\n  EOF\n'
        hits = self.assert_fires(_workflow(_stage(desc)))
        self.assertIn("$UNBOUND", hits[0].message)

    # PR #433 review (linter_shell.py _assigned_names): parse_shell flattened
    # commands from command substitutions into script.commands, so an
    # assignment made in a child shell counted as a binding for the stage's
    # shell, which never sees it.

    def test_assignment_in_child_shell_does_not_bind_the_parent(self) -> None:
        cases = {
            "command substitution": 'echo "$(FOO=bar true)"; echo "$FOO"',
            "subshell group": '( FOO=1 ); echo "$FOO"',
            "backticks": 'echo `FOO=1 true`; echo "$FOO"',
            "process substitution": 'diff <(FOO=1 sort a) b; echo "$FOO"',
            "loop variable in a group": '( for FOO in a; do :; done ); echo "$FOO"',
            "sibling child shell": '( FOO=1 ); ( echo "$FOO" )',
        }
        for label, line in cases.items():
            with self.subTest(label):
                hits = self.assert_fires(_workflow(_stage(_fenced(line))))
                self.assertIn("$FOO", hits[0].message)

    def test_binding_visible_where_the_shell_sees_it(self) -> None:
        cases = {
            "parent binding inside a child": 'FOO=1; echo "$(echo "$FOO")"',
            "brace group": '{ FOO=1; }; echo "$FOO"',
            "export": 'export FOO=1; echo "$FOO"',
            "binding and use in one child": '( FOO=1; echo "$FOO" )',
            "read and use in one substitution": 'echo "$(read -r FOO; echo "$FOO")"',
            "outer child binding inside an inner one": '( FOO=1; ( echo "$FOO" ) )',
        }
        for label, line in cases.items():
            with self.subTest(label):
                self.assert_silent(_workflow(_stage(_fenced(line))))


if __name__ == "__main__":
    unittest.main()
