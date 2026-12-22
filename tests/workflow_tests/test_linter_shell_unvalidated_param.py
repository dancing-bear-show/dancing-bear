"""Tests for the shell-unvalidated-param lint rule (workflow.linter_shell, workflow.shell_text), plus linting of included fragments.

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

import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.helpers.shell_lint import (
    BARE_PYTHON,
    OLLAMA_PARAMS,
    OLLAMA_RULE,
    _fenced,
    _hits,
    _lint,
    _lint_text,
    _RuleCase,
    _stage,
    _workflow,
)
from workflow.linter import lint_workflow
from workflow.linter_shell_stage import (
    RULE_PYTHON_NOT_ISOLATED,
    RULE_UNBOUND_VARIABLE,
    RULE_UNVALIDATED_PARAM,
)

# ---------------------------------------------------------------------------
# shell-unvalidated-param
# ---------------------------------------------------------------------------

# qwen-local-handler.yaml survey stage at 6474c76e (PR #391 round 0), the
# class that took 30 threads over 11 rounds.
_OLLAMA_PROBE = """
    Probe each layer:

      command -v ollama || echo "ollama: absent"
      curl -sS -m 3 -f -o /dev/null {ollama_host}/api/tags && echo "http: ok" || echo "http: unreachable"
"""


_CHECK_PARAMS = """
    Validate the host first:

      ./bin/workflow check-params "{workspace}"/manifest.json \\
        --check 'ollama_host=https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?'
"""


class TestUnvalidatedParam(_RuleCase):
    rule = RULE_UNVALIDATED_PARAM

    def test_fires_on_historical_unvalidated_host(self) -> None:
        hits = self.assert_fires(_workflow(_stage(_OLLAMA_PROBE), params=OLLAMA_PARAMS))
        self.assertIn("'{ollama_host}'", hits[0].message)
        self.assertIn("curl -sS", hits[0].message)

    def test_double_quotes_do_not_count_as_validation(self) -> None:
        # qwen-job-type.yaml write-handler at 6474c76e: quoted, still injectable.
        desc = 'Commit:\n\n  git commit -m "feat(worker): add {job_type} demo handler"\n'
        self.assert_fires(_workflow(_stage(desc), params='job_type: "qwen_patch"'))

    def test_param_rules_entry_validates(self) -> None:
        self.assert_silent(
            _workflow(_stage(_OLLAMA_PROBE), params=OLLAMA_PARAMS, rules=OLLAMA_RULE)
        )

    def test_check_params_in_same_stage_validates(self) -> None:
        self.assert_silent(_workflow(_stage(_CHECK_PARAMS + _OLLAMA_PROBE), params=OLLAMA_PARAMS))

    def test_check_params_as_argument_to_another_command_does_not_validate(self) -> None:
        # A token merely ENDING in "check-params" that is an argument to some
        # other command (here, echo) is not a real check-params invocation --
        # no check-params process ever ran, so the later {ollama_host} use
        # must still be flagged.
        desc = (
            "  echo check-params --check 'ollama_host=https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?'\n"
            + _OLLAMA_PROBE
        )
        hits = self.assert_fires(_workflow(_stage(desc), params=OLLAMA_PARAMS))
        self.assertIn("'{ollama_host}'", hits[0].message)

    def test_check_params_run_by_another_program_does_not_validate(self) -> None:
        # PR #437 thread PRRT_kwDOQr1kjM6m6V99: any path-qualified program
        # word used to count as the workflow CLI, so an arbitrary executable
        # given a check-params operand suppressed the rule though no
        # check-params ever ran. A bare `check-params` names no executable.
        for program in ("/tmp/anything", "./bin/evil", "check-params"):  # nosec B108 - fixture text, never opened
            with self.subTest(program=program):
                operands = "" if program == "check-params" else " check-params"
                desc = _fenced(f"{program}{operands} m.json --check host=trusted\n\necho {{host}}")
                hits = self.assert_fires(_workflow(_stage(desc), params='host: "example.com"'))
                self.assertIn("'{host}'", hits[0].message)

    def test_workflow_cli_by_any_path_validates(self) -> None:
        # Fenced so the parser, not the prose heuristic that picks shell
        # lines out of a description, decides what the call runs.
        for program in ("./bin/workflow", "/opt/repo/bin/workflow", "workflow"):
            with self.subTest(program=program):
                desc = _fenced(
                    f"{program} check-params m.json --check host=trusted\n\necho {{host}}"
                )
                self.assert_silent(_workflow(_stage(desc), params='host: "example.com"'))

    def test_check_params_in_a_child_shell_does_not_validate(self) -> None:
        # PR #437 thread PRRT_kwDOQr1kjM6njyuA: echo masks the check's
        # failure, yet the call was credited to this stage and its descendants.
        check = 'echo "$(./bin/workflow check-params m.json --check host=trusted)"'
        same = _fenced(f"{check}\n\necho {{host}}")
        hits = self.assert_fires(_workflow(_stage(same), params='host: "example.com"'))
        self.assertEqual(hits[0].stage, "work")
        descendant = _workflow(
            _stage(_fenced(check), name="init"),
            _stage(_fenced("echo {host}"), name="use", depends_on="[init]"),
            params='host: "example.com"',
        )
        hits = self.assert_fires(descendant)
        self.assertEqual(hits[0].stage, "use")

    def test_check_params_whose_failure_is_masked_does_not_validate(self) -> None:
        # Same thread: credit only a check whose exit status can stop the stage.
        call = "./bin/workflow check-params m.json --check host=trusted"
        for line in (
            f"{call} || true",
            f"! {call}",
            f"{call} | tee log",
            f"{call} &",
            f"if {call}; then :; fi",
            f"false || {call}",
            f"( {call} )",
            f"local H=$({call} --print host)",
            f"H=$({call} --print host; true)",
        ):
            with self.subTest(line=line):
                desc = _fenced(f"{line}\n\necho {{host}}")
                self.assert_fires(_workflow(_stage(desc), params='host: "example.com"'))

    def test_check_params_whose_failure_stops_the_stage_validates(self) -> None:
        # Happy path: a plain call, one joined by && or followed by `|| exit`,
        # and the capture idiom the qwen workflows use (an assignment-only
        # command exits with its substitution's status).
        call = "./bin/workflow check-params m.json --check host=trusted"
        for line in (
            call,
            f"{call} && echo ok",
            f"{call} || exit 1",
            f"H=$({call} --print host) || exit 1",
            f"H=$({call} --print host)",
        ):
            with self.subTest(line=line):
                desc = _fenced(f"{line}\n\necho {{host}}")
                self.assert_silent(_workflow(_stage(desc), params='host: "example.com"'))
                yaml_text = _workflow(
                    _stage(_fenced(line), name="init"),
                    _stage(_fenced("echo {host}"), name="use", depends_on="[init]"),
                    params='host: "example.com"',
                )
                self.assert_silent(yaml_text)

    def test_placeholder_in_shell_comment_still_fires(self) -> None:
        # Copilot "Previously missed" on PR #437 asked for comments to be
        # skipped. Not for this rule: the value is substituted into the text
        # before the shell reads it, so a newline in it ends the comment and
        # the rest runs -- the break-out param_guard.py documents for a
        # quoted heredoc. shell-unbound-variable does skip comments.
        desc = "Run:\n\n  echo ok # document {host} and $UNBOUND\n"
        result = _lint(_workflow(_stage(desc), params='host: "example.com"'))
        self.assertEqual(len(_hits(result, self.rule)), 1, msg=[w.message for w in result.warnings])
        self.assertEqual(_hits(result, RULE_UNBOUND_VARIABLE), [])

    def test_check_params_after_the_use_does_not_validate_it(self) -> None:
        # PR #433 review: check-params validation must respect ordering. A
        # {ollama_host} used BEFORE a same-stage check-params --check call has
        # already reached shell by the time the check runs, so it must still
        # be flagged -- the check protects only uses that come after it.
        desc = _OLLAMA_PROBE + _CHECK_PARAMS
        hits = self.assert_fires(_workflow(_stage(desc), params=OLLAMA_PARAMS))
        self.assertIn("'{ollama_host}'", hits[0].message)

    def test_check_params_after_the_use_in_a_later_fence_does_not_validate_it(self) -> None:
        # PR #433 review r4118013911: extract_shell_segments used to
        # concatenate all fence segments before all line segments, so a line
        # segment's index never reflected its real position relative to a
        # fence segment -- a use extracted as a LINE segment sorted after a
        # check-params call extracted as a FENCE segment even when the use
        # appears first in the real source. Exact triage repro shape: a plain
        # {host} use, then a fenced check-params call for the same param.
        desc = (
            "Probe {host}:\n\n"
            "  echo {host}\n\n"
            "```bash\n"
            "./bin/workflow check-params m.json --check host=trusted\n"
            "```\n"
        )
        hits = self.assert_fires(_workflow(_stage(desc), params='host: "example.com"'))
        self.assertIn("'{host}'", hits[0].message)

    def test_check_params_in_earlier_fence_validates_a_later_line_use(self) -> None:
        # Happy-path sibling of the above: when the fenced check-params call
        # genuinely comes FIRST in the real source and the plain-line use
        # comes after it, the use is validated and the rule stays silent --
        # confirms the fix orders by real offset, not just "line beats fence".
        desc = (
            "```bash\n"
            "./bin/workflow check-params m.json --check host=trusted\n"
            "```\n\n"
            "Probe {host}:\n\n"
            "  echo {host}\n"
        )
        self.assert_silent(_workflow(_stage(desc), params='host: "example.com"'))

    def test_unquoted_heredoc_body_placeholder_fires(self) -> None:
        # Unlinked triage finding shell_text.py:305, end to end: before the
        # heredoc-body fix, _line_segments emitted only the "cat <<EOF"
        # opener line, so {host} substituted into the body never appeared in
        # any segment's text and this rule never saw it -- a real
        # security-relevant gap, since the body genuinely shell-expands at
        # runtime.
        desc = 'Write the file:\n\n  cat > "$TMPDIR/notes.txt" <<EOF\n  {host}\n  EOF\n'
        hits = self.assert_fires(_workflow(_stage(desc), params='host: "example.com"'))
        self.assertIn("'{host}'", hits[0].message)

    def test_quoted_heredoc_body_placeholder_fires(self) -> None:
        # PR #437 thread PRRT_kwDOQr1kjM6nOAmF: a quoted delimiter stops the
        # SHELL expanding the body, but {host} is substituted into the text
        # before bash parses it, so a value of "EOF\n<command>" closes the
        # heredoc and runs the rest (param_guard.py's module docstring). The
        # body was dropped from line segments and skipped as inert in fences.
        for desc in (
            "Write the file:\n\n  cat > \"$TMPDIR/notes.txt\" <<'EOF'\n  {host}\n  EOF\n",
            "```bash\n\ncat > \"$TMPDIR/notes.txt\" <<'EOF'\n\n{host}\n\nEOF\n\n```\n",
        ):
            with self.subTest(desc=desc):
                hits = self.assert_fires(_workflow(_stage(desc), params='host: "example.com"'))
                self.assertIn("'{host}'", hits[0].message)

    def test_quoted_heredoc_body_placeholder_with_param_rule_is_silent(self) -> None:
        # Happy path: an engine-enforced rule constrains the value first.
        desc = "Write the file:\n\n  cat > \"$TMPDIR/notes.txt\" <<'EOF'\n  {host}\n  EOF\n"
        self.assert_silent(
            _workflow(_stage(desc), params='host: "example.com"', rules="host: '[a-z.]+'")
        )

    def test_check_params_in_ancestor_stage_validates(self) -> None:
        yaml_text = _workflow(
            _stage(_CHECK_PARAMS, name="init"),
            _stage("Relay stage.", name="middle", depends_on="[init]"),
            _stage(_OLLAMA_PROBE, name="probe", depends_on="[middle]"),
            params=OLLAMA_PARAMS,
        )
        self.assert_silent(yaml_text)

    def test_check_params_in_unrelated_stage_does_not_validate(self) -> None:
        yaml_text = _workflow(
            _stage(_CHECK_PARAMS, name="sibling"),
            _stage(_OLLAMA_PROBE, name="probe"),
            params=OLLAMA_PARAMS,
        )
        hits = self.assert_fires(yaml_text)
        self.assertEqual(hits[0].stage, "probe")

    def test_check_of_another_param_does_not_validate(self) -> None:
        other = _CHECK_PARAMS.replace("ollama_host=", "model_tag=")
        self.assert_fires(_workflow(_stage(other + _OLLAMA_PROBE), params=OLLAMA_PARAMS))

    def test_later_commands_check_flag_does_not_validate_earlier_call(self) -> None:
        # PR #433 review: _check_param_names_at scanned to the end of the
        # segment with no stop at a command separator, so a later unrelated
        # command's --check flag (here, after echo, joined by ';') could
        # donate a spec to an earlier, unrelated check-params invocation.
        desc = (
            '  ./bin/workflow check-params "{workspace}/manifest.json"; '
            "echo --check 'ollama_host=https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?'\n"
        ) + _OLLAMA_PROBE
        hits = self.assert_fires(_workflow(_stage(desc), params=OLLAMA_PARAMS))
        self.assertIn("'{ollama_host}'", hits[0].message)

    def test_prose_mention_is_not_shell(self) -> None:
        desc = "Probe {ollama_host} and record whether it answers.\n\nReport `{ollama_host}` as down.\n"
        self.assert_silent(_workflow(_stage(desc), params=OLLAMA_PARAMS))

    def test_engine_guarded_placeholders_are_exempt(self) -> None:
        desc = "Run:\n\n  ls {workspace}/outputs {work_dir}\n"
        self.assert_silent(_workflow(_stage(desc), params='work_dir: "out"'))

    def test_fragment_stage_judged_against_importer_rules(self) -> None:
        """A shared fragment's params are the importer's -- judge them there."""
        fragment = "fragment: true\nstages:\n" + _stage(
            "Read the PR:\n\n  ./bin/github pr view --pr {pr_number}\n", name="fetch"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            frag = Path(tmp_dir) / "frag.yaml"
            frag.write_text(fragment, encoding="utf-8")
            include = f'include:\n  - path: {frag}\n    prefix: ""\n'
            own = _stage("Prepare.", name="prep")
            unruled = _lint_text(_workflow(own, params='pr_number: ""', tail=include), tmp_dir)
            ruled = _lint_text(
                _workflow(
                    own, params='pr_number: ""', rules="pr_number: '[1-9][0-9]*'", tail=include
                ),
                tmp_dir,
            )
            standalone = lint_workflow(frag)
        self.assertTrue(unruled.valid, msg=unruled.errors)
        self.assertEqual([w.stage for w in _hits(unruled, self.rule)], ["fetch"])
        self.assertEqual(_hits(ruled, self.rule), [])
        self.assertEqual(_hits(standalone, self.rule), [], msg="fragment declares no params itself")

    def test_has_teeth(self) -> None:
        self.assert_has_teeth(_workflow(_stage(_OLLAMA_PROBE), params=OLLAMA_PARAMS))

    # ------------------------------------------------------------------
    # Grammar parity tests (shared PLACEHOLDER_RE from placeholders.py)
    # ------------------------------------------------------------------

    def test_placeholder_in_json_wrapper_fires(self) -> None:
        # Missed-warning case: the old regex had a (?!\}) closing lookahead
        # that skipped {name} when it was immediately followed by a }, as in
        # '{"value": {name}}'. The engine substitutes this correctly, so the
        # linter must flag it too.
        desc = "Run:\n\n  curl -d '{\"value\": {name}}' http://example.com\n"
        hits = self.assert_fires(_workflow(_stage(desc), params='name: "default"'))
        self.assertIn("'{name}'", hits[0].message)

    def test_shell_expansion_not_flagged_as_placeholder(self) -> None:
        # False-warning case: the old regex lacked the $ lookbehind that
        # placeholders.py has, so ${name} (a shell variable expansion) was
        # wrongly treated as a workflow placeholder. It must not fire.
        desc = "Run:\n\n  echo ${name}\n"
        self.assert_silent(_workflow(_stage(desc), params='name: "default"'))

    def test_plain_placeholder_still_fires(self) -> None:
        # Happy path: the shared grammar still catches plain {name}.
        desc = "Run:\n\n  echo {name}\n"
        hits = self.assert_fires(_workflow(_stage(desc), params='name: "default"'))
        self.assertIn("'{name}'", hits[0].message)

    def test_escaped_placeholder_does_not_fire(self) -> None:
        # Happy path: {{name}} must not be treated as a placeholder.
        desc = "Run:\n\n  echo '{{name}}'\n"
        self.assert_silent(_workflow(_stage(desc), params='name: "default"'))


class TestIncludedFragmentsAreLinted(unittest.TestCase):
    """PR #433 review: an included fragment's context-free rules must run too.

    check_shell_rules skips unbound-variable/fan-out/isolation/guard-refused/
    validate-writes for stages inlined from a fragment, on purpose: those rules
    need the fragment's OWN params, not the importer's. Before this fix nothing
    ever ran them on the fragment's side either -- lint_workflow only checked
    that the include file exists, never linted its content -- so those rules
    silently never ran on an included stage at all.
    """

    def test_parent_lint_surfaces_fragment_context_free_findings(self) -> None:
        fragment = "fragment: true\nstages:\n" + _stage(BARE_PYTHON, name="probe")
        with tempfile.TemporaryDirectory() as tmp_dir:
            frag = Path(tmp_dir) / "frag.yaml"
            frag.write_text(fragment, encoding="utf-8")
            include = f'include:\n  - path: {frag}\n    prefix: ""\n'
            own = _stage("Prepare.", name="prep")
            result = _lint_text(_workflow(own, tail=include), tmp_dir)
        hits = _hits(result, RULE_PYTHON_NOT_ISOLATED)
        self.assertEqual(len(hits), 1, msg=[w.message for w in result.warnings])
        self.assertIn("frag.yaml:probe", hits[0].stage)

    def test_parent_lint_is_silent_when_fragment_has_no_findings(self) -> None:
        # Sad-path companion: a fragment with no context-free violation must
        # not manufacture a finding just because it is now linted.
        fragment = "fragment: true\nstages:\n" + _stage(
            "Run:\n\n  python3 -I -S -c 'print(1)'\n", name="probe"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            frag = Path(tmp_dir) / "frag.yaml"
            frag.write_text(fragment, encoding="utf-8")
            include = f'include:\n  - path: {frag}\n    prefix: ""\n'
            own = _stage("Prepare.", name="prep")
            result = _lint_text(_workflow(own, tail=include), tmp_dir)
        self.assertEqual(_hits(result, RULE_PYTHON_NOT_ISOLATED), [])
        self.assertTrue(result.valid, msg=result.errors)


if __name__ == "__main__":
    unittest.main()
