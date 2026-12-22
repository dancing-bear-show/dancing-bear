"""Tests for the shell-unquoted-fan-out-key and validate-stage-writes-output lint rules (workflow.linter_shell).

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

from tests.workflow_tests.helpers.shell_lint import _RuleCase, _stage, _workflow
from workflow.linter_shell_stage import RULE_UNQUOTED_FAN_OUT_KEY, RULE_VALIDATE_WRITES_OUTPUT

# ---------------------------------------------------------------------------
# shell-unquoted-fan-out-key
# ---------------------------------------------------------------------------


def _fan_out_workflow(command: str) -> str:
    """coverage-uplift.yaml reuse-sweep shape at 04913a0f: fan-out over domains."""
    return _workflow(
        _stage("List domains.", name="gather", extra="    writes_to:\n      - domains.json\n"),
        _stage(
            f"Sweep one domain:\n\n  {command}\n",
            name="reuse-sweep",
            depends_on="[gather]",
            extra=(
                "    reads_from: [gather]\n"
                "    fan_out:\n      source: gather\n      field: domains\n      key: domain\n"
            ),
        ),
    )


# ---------------------------------------------------------------------------
# validate-stage-writes-output
# ---------------------------------------------------------------------------

# qwen-local-handler.yaml verify stage at e4a37006 (PR #391): kind validate,
# so this object was replaced by the generic findings array.
_VERIFY = """
    Prove the stack works end to end.

    Write {workspace}/validation/verify.json:
      {
        "verified": true|false,
        "detail": "..."
      }
"""


class TestUnquotedFanOutKey(_RuleCase):
    rule = RULE_UNQUOTED_FAN_OUT_KEY

    _HISTORICAL = 'grep -rn "^def make_" tests/{domain}/'

    def test_fires_on_historical_unquoted_key(self) -> None:
        hits = self.assert_fires(_fan_out_workflow(self._HISTORICAL))
        self.assertIn("'{domain}'", hits[0].message)

    def test_quoted_key_is_silent(self) -> None:
        self.assert_silent(_fan_out_workflow('grep -rn "^def make_" "tests/{domain}/"'))

    def test_key_inside_command_substitution_in_quotes_is_quoted(self) -> None:
        self.assert_silent(_fan_out_workflow('echo "$(ls "tests/{domain}")"'))

    def test_key_in_prose_is_silent(self) -> None:
        self.assert_silent(_fan_out_workflow("Record findings for {domain} only."))

    def test_key_after_apostrophe_in_comment_fires(self) -> None:
        # An apostrophe in a comment opens no quote; read raw, it marked the
        # rest of the segment single-quoted and hid the unquoted key.
        self.assert_fires(_fan_out_workflow("echo ok # don't\n  rm {domain}"))

    def test_key_in_comment_is_silent(self) -> None:
        # Agent fan-out keys are held to [A-Za-z0-9][A-Za-z0-9._-]* by the
        # orchestrator (SKILL.md SAFE_KEY_VALUE): no newline can end a comment.
        self.assert_silent(_fan_out_workflow("echo ok # sweep {domain}"))

    def test_key_in_quoted_heredoc_body_is_silent(self) -> None:
        # PR #437 thread PRRT_kwDOQr1kjM6nOAmF, checked for this rule too: the
        # same allowlist means no value can carry the newline that ends a
        # quoted heredoc, so the body stays inert here (unlike a {param}).
        self.assert_silent(_fan_out_workflow("cat <<'EOF'\n  {domain}\n  EOF"))

    def test_has_teeth(self) -> None:
        self.assert_has_teeth(_fan_out_workflow(self._HISTORICAL))


class TestValidateStageWritesOutput(_RuleCase):
    rule = RULE_VALIDATE_WRITES_OUTPUT

    def test_fires_on_historical_validate_stage(self) -> None:
        hits = self.assert_fires(_workflow(_stage(_VERIFY, kind="validate")))
        self.assertIn("validation/verify.json", hits[0].message)

    def test_execute_stage_is_silent(self) -> None:
        self.assert_silent(_workflow(_stage(_VERIFY, kind="execute")))

    def test_validate_stage_without_write_instruction_is_silent(self) -> None:
        self.assert_silent(_workflow(_stage("Check the outputs agree.", kind="validate")))

    def test_fires_on_create_verb_and_non_listed_extension(self) -> None:
        # Copilot PR #433 r4099834597: only Write/Save and five extensions
        # were recognised, so "Create ... result.json" passed silently.
        hits = self.assert_fires(
            _workflow(
                _stage("Create {workspace}/outputs/result.json with the findings.", kind="validate")
            )
        )
        self.assertIn("outputs/result.json", hits[0].message)

    def test_fires_on_emit_output_produce_verbs(self) -> None:
        for verb in ("Emit", "Output", "Produce"):
            desc = f"{verb} {{workspace}}/outputs/summary.log now."
            with self.subTest(verb=verb):
                self.assert_fires(_workflow(_stage(desc, kind="validate")))

    def test_fires_on_colon_after_to(self) -> None:
        # An unlinked finding: "Write to: {workspace}/..." never matched
        # because the regex required "to" to be followed directly by
        # whitespace, with no punctuation allowed in between.
        hits = self.assert_fires(
            _workflow(_stage("Write to: {workspace}/outputs/result.json", kind="validate"))
        )
        self.assertIn("outputs/result.json", hits[0].message)

    def test_no_colon_after_to_still_fires(self) -> None:
        # Sad path for the same fix: the plain "to " form (no punctuation)
        # must keep matching after the colon is made optional.
        hits = self.assert_fires(
            _workflow(_stage("Write to {workspace}/outputs/result.json", kind="validate"))
        )
        self.assertIn("outputs/result.json", hits[0].message)

    def test_has_teeth(self) -> None:
        self.assert_has_teeth(_workflow(_stage(_VERIFY, kind="validate")))


if __name__ == "__main__":
    unittest.main()
