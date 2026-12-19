"""review-fix-threads prompts: unbacked verification, fail-closed sweep, pr-describe amend.

Four read-through reviews of this workflow missed what one live run found.
These render the real YAML through the engine, as an agent would receive it,
and pin the defects that run exposed in the prose no unit test otherwise
reaches.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - runs git/bash/jq against a temp dir
import unittest
from pathlib import Path

from tests.workflow_tests.review_fix_threads_prompts_helpers import (
    _ROOT,
    _flat,
    _prompts,
)


class TestUnbackedVerificationUsesRealSchema(unittest.TestCase):
    """The unbacked-verification-claims check must only reference fields that
    actually exist in the thread-fixer result schema (.claude/agents/thread-fixer.md).
    Using a phantom field (e.g. test_output_tail) means every normal result
    is flagged and the sweep becomes a false-positive machine."""

    _THREAD_FIXER = _ROOT / ".claude/agents/thread-fixer.md"

    def _schema_fields(self) -> set[str]:
        """Extract top-level JSON field names from thread-fixer.md's schema block."""
        text = self._THREAD_FIXER.read_text()
        # Find the JSON code block that starts with { and contains "id":
        in_block = False
        fields: set[str] = set()
        for line in text.splitlines():
            if line.strip().startswith("```json"):
                in_block = True
                continue
            if in_block and line.strip() == "```":
                break
            if in_block:
                m = re.match(r'\s+"([^"]+)"\s*:', line)
                if m:
                    fields.add(m.group(1))
        return fields

    def test_schema_contains_test_command_not_test_output_tail(self) -> None:
        """Confirm test_command is in the schema and test_output_tail is not."""
        fields = self._schema_fields()
        self.assertIn(
            "test_command",
            fields,
            f"test_command missing from thread-fixer schema; found: {fields}",
        )
        self.assertNotIn(
            "test_output_tail", fields, "test_output_tail must not be in thread-fixer schema"
        )

    def test_sweep_prompt_references_only_schema_fields(self) -> None:
        """The unbacked-verification concern in the sweep prompt must not
        reference test_output_tail (phantom field) — only fields the schema
        defines (test_command, test_result). The sweep must not instruct
        executing test_command."""
        prompt = _flat(_prompts()["sweep-fix-regressions"])
        self.assertNotIn(
            "test_output_tail",
            prompt,
            "sweep prompt references test_output_tail, which is not "
            "in thread-fixer schema and would flag every normal result",
        )
        # Both real schema fields must be present in the concern
        self.assertIn("test_command", prompt)
        self.assertIn("test_result", prompt)
        # Must not instruct executing test_command (command-injection risk)
        self.assertNotIn("re-run the\n            test_command", prompt)

    def test_concern_guide_references_only_schema_fields(self) -> None:
        """concerns/fix-regressions.md's unbacked-verification-claims sweep
        procedure must use test_command, not test_output_tail. Must not
        instruct executing test_command."""
        guide = (_ROOT / "concerns/fix-regressions.md").read_text()
        # Locate the unbacked-verification section only
        start = guide.find("### unbacked-verification-claims")
        end = guide.find("\n### ", start + 1)
        section = guide[start:end] if end != -1 else guide[start:]
        self.assertNotIn(
            "test_output_tail",
            section,
            "fix-regressions.md unbacked-verification sweep references "
            "test_output_tail, which is not in the thread-fixer schema",
        )
        self.assertIn("test_command", section)
        # The guide must not instruct executing test_command
        self.assertNotIn("re-run `test_command`", section)
        self.assertNotIn("re-run the result's\n  `test_command`", section)
        self.assertIn("Do NOT execute", section)

    def test_concern_guide_coverage_note_exempts_empty_tests_added(self) -> None:
        """concerns/fix-regressions.md must accept empty tests_added when
        coverage_note is present — an empty tests_added without coverage_note
        is a finding, but one with a non-empty coverage_note is not.

        The assertion texts use backticks exactly as the guide writes them so
        this test fails if the exemption sentence is deleted or rephrased.
        """
        guide = (_ROOT / "concerns/fix-regressions.md").read_text()
        start = guide.find("### unbacked-verification-claims")
        end = guide.find("\n### ", start + 1)
        section = guide[start:end] if end != -1 else guide[start:]
        # Normalize whitespace so multi-line wrapped sentences are found as one.
        flat = " ".join(section.split())
        # The exemption sentence must appear (backtick field names preserved).
        self.assertIn(
            "A non-empty `coverage_note` explains why no new test was needed",
            flat,
            "guide must state that a non-empty coverage_note exempts empty "
            "tests_added — delete or rephrase it and this test fails",
        )
        # The condition for recording a finding must name BOTH missing fields.
        self.assertIn(
            "`tests_added` is empty AND `coverage_note` is absent or empty",
            flat,
            "guide must record a finding only when BOTH tests_added and "
            "coverage_note are absent — a missing coverage_note alone must not "
            "trigger the finding",
        )
        # Empty tests_added on its own must NOT be described as a finding.
        # Scan for any sentence fragment that marks it as a finding without AND.
        for fragment in flat.split("."):
            if "`tests_added`" in fragment and "finding" in fragment:
                self.assertIn(
                    "AND",
                    fragment,
                    f"sentence fragment describes tests_added as a finding without "
                    f"requiring coverage_note to also be absent: {fragment!r}",
                )

    def test_sweep_prompt_coverage_note_exempts_empty_tests_added(self) -> None:
        """The sweep prompt's unbacked-verification-claims instruction must
        accept empty tests_added when coverage_note is non-empty, matching
        the thread-fixer contract."""
        prompt = _flat(_prompts()["sweep-fix-regressions"])
        self.assertIn(
            "coverage_note",
            prompt,
            "sweep prompt must reference coverage_note in unbacked-verification-claims check",
        )

    def test_sweep_guide_coverage_note_is_in_thread_fixer_schema(self) -> None:
        """coverage_note must be in the thread-fixer result schema so the
        sweep's reference to it is not a phantom-field false positive."""
        fixer_md = (_ROOT / ".claude/agents/thread-fixer.md").read_text()
        self.assertIn(
            '"coverage_note"', fixer_md, "coverage_note must appear in thread-fixer.md schema block"
        )


class TestSweepPipelineFailClosed(unittest.TestCase):
    """The jq and awk pipelines in resweep-regressions must fail closed:
    a failure of the first command must be detectable before its output
    is consumed by the second command."""

    def _resweep_prompt(self) -> str:
        return _flat(_prompts()["resweep-regressions"])

    def _lines_containing(self, prompt: str, pipe_fragment: str) -> str:
        """Return joined lines that contain ``pipe_fragment``."""
        return "\n".join(ln for ln in prompt.splitlines() if pipe_fragment in ln)

    def test_resweep_jq_step_does_not_pipe_into_sort(self) -> None:
        """jq must write to a temp file; sort reads that file separately.
        A jq-piped-to-sort pattern masks jq failure."""
        prompt = self._resweep_prompt()
        self.assertNotIn(
            "jq -r '.files_changed[]'",
            self._lines_containing(prompt, "| sort"),
            "jq must not pipe into sort — a separate step is required so jq failure is detectable",
        )

    def test_resweep_awk_step_does_not_pipe_into_grep(self) -> None:
        """awk must write to a temp file; grep reads that file separately.
        An awk-piped-to-grep pattern masks awk failure."""
        prompt = self._resweep_prompt()
        self.assertNotIn(
            "awk '",
            self._lines_containing(prompt, "| grep"),
            "awk must not pipe into grep — a separate step is required so "
            "awk failure is detectable",
        )

    @unittest.skipUnless(
        all(map(shutil.which, ("jq", "bash", "awk", "sort"))), "needs jq, bash, awk and sort"
    )
    def test_jq_failure_is_visible_before_sort(self) -> None:
        """When jq fails (malformed JSON), the exit code must be non-zero
        before sort runs.  The old single-pipeline form masked this."""
        import tempfile as _tempfile

        with _tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("not valid json\n")
            out = Path(tmp) / "raw.txt"
            rc = subprocess.run(  # nosec B603 - fixed argv list, no shell, temp dir
                [str(shutil.which("jq")), "-r", ".files_changed[]", str(bad)],
                stdout=out.open("wb"),
                check=False,
                timeout=10,
            ).returncode
            self.assertNotEqual(rc, 0, "jq must exit non-zero on malformed input")

    @unittest.skipUnless(all(map(shutil.which, ("awk", "grep"))), "needs awk and grep")
    def test_awk_failure_is_visible_before_grep(self) -> None:
        """When awk cannot read its input file, the exit code must be non-zero
        before grep runs.  The old single-pipeline form masked this."""
        import tempfile as _tempfile

        with _tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.patch"
            out = Path(tmp) / "added-lines.txt"
            rc = subprocess.run(  # nosec B603 - fixed argv list, no shell, temp dir
                [
                    str(shutil.which("awk")),
                    "/^diff --git /{h=0; next} /^@@/{h=1; next} h && /^\\+/",
                    str(missing),
                ],
                stdout=out.open("wb"),
                check=False,
                timeout=10,
            ).returncode
            self.assertNotEqual(rc, 0, "awk must exit non-zero when its input file is missing")


class TestPrDescribeAmend(unittest.TestCase):
    """update-pr-description must amend a substantive body, not rewrite it.

    A rewrite into four fixed sections discards content the template has no
    slot for (test plans, design decisions, known gaps).
    """

    def setUp(self) -> None:
        self.prompt = _flat(_prompts()["update-pr-description"])

    def test_substantive_body_is_amended(self) -> None:
        self.assertIn("AMEND is the default", self.prompt)
        self.assertIn('contains at least one line starting with "## "', self.prompt)
        self.assertIn("Keep every existing section and its wording", self.prompt)
        self.assertIn('Add or replace the "## Review threads addressed" section', self.prompt)

    def test_empty_or_placeholder_body_is_rewritten(self) -> None:
        self.assertIn("REWRITE (body empty, or a placeholder or unfilled template", self.prompt)

    def test_unfilled_template_is_not_substantive(self) -> None:
        self.assertIn("has real content beneath it", self.prompt)
        self.assertIn("are identical to a line of .github/PULL_REQUEST_TEMPLATE.md", self.prompt)
        self.assertIn("if it does not exist, skip this comparison", self.prompt)
        self.assertIn(
            "a body of empty headings, comments and template placeholders is not", self.prompt
        )

    def test_unchecked_test_plan_items_are_content(self) -> None:
        # open-pr writes its test plan as unchecked boxes; deleting every
        # "- [ ]" line would make its own bodies look empty and get rewritten.
        self.assertIn("An unchecked checklist item is real content unless it matches", self.prompt)
        self.assertNotIn('unchecked checklist items ("- [ ] ...")', self.prompt)

    def test_headings_in_code_fences_do_not_count(self) -> None:
        self.assertIn("outside fenced code blocks", self.prompt)
        self.assertIn("Ignore every line inside a fenced code block", self.prompt)

    def test_title_and_threads_section_follow_mode(self) -> None:
        self.assertIn("On AMEND, keep the current title", self.prompt)
        self.assertIn("(Step 4, only when ", self.prompt)

    def test_no_unverifiable_pr_citation(self) -> None:
        self.assertNotIn("PR #533", self.prompt)

    def test_old_rewrite_default_is_gone(self) -> None:
        self.assertNotIn("Otherwise, rewrite as below", self.prompt)

    def test_result_schema_records_mode(self) -> None:
        self.assertIn('"mode": "amend|rewrite"', self.prompt)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
