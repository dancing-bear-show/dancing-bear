"""cli-expansion-build embeds one changed-set parser in several stages; pin that
the copies are byte-identical and that the script parses porcelain -z output.
The CLAIMED SET text is likewise embedded in three stages and must match."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / "workflows" / "code" / "cli-expansion-build.yaml"
COPY_RE = re.compile(r"\./bin/py -I -c '(import sys,os,json;it=iter.*?)' ")
HEADER_RE = re.compile(r"^# {3}(import sys,os,json;it=iter.*)$", re.M)
CLAIMED_RE = re.compile(r"CLAIMED SET \(canonical text.*?by definition\)\.", re.S)
# prepare-branch, integration-review, green-suite, write-changed-files,
# checkpoint-commit, commit-review-fixes.
STAGE_COPIES = 6

SHARED = Path(__file__).resolve().parents[2] / "workflows" / "shared"
EXPAND_COVERAGE = SHARED / "expand-coverage.yaml"
BATCH_FIX_VERIFY = SHARED / "batch-fix-verify.yaml"
VERDICT_SCRIPT_RE = re.compile(
    r"\./bin/py -I -c '(import sys,re,json;t=open.*?)' LOG EXIT_CODE BASE_JSON"
)
VERDICT_TEXT_RE = re.compile(r"SUITE VERDICT \(canonical text.*?is red\.", re.S)
# Copies per file: header + prepare-branch + green-suite + coverage-gate + verify;
# identify-gaps + verify-coverage; verify-fixes.
VERDICT_COPIES = {WORKFLOW: 5, EXPAND_COVERAGE: 2, BATCH_FIX_VERIFY: 1}


def _verdict_texts(path: Path) -> list[str]:
    # Drop YAML comment markers (the header copy), undo the escaping of the
    # double-quoted verify scalar, then collapse whitespace.
    text = re.sub(r"^\s*# ?", "", path.read_text(), flags=re.M)
    return [" ".join(m.replace('\\"', '"').split()) for m in VERDICT_TEXT_RE.findall(text)]


def _verdict_script() -> str:
    return " ".join(_verdict_texts(WORKFLOW)[0].split("' LOG EXIT_CODE")[0].split("-c '", 1)[1:])


def _verdict(log: str, exit_code: str, baseline: list[str] | None = None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        log_path = Path(tmp) / "run.log"
        log_path.write_text(log)
        base_arg = "-"
        if baseline is not None:
            base = Path(tmp) / "b.json"
            base.write_text(json.dumps({"baseline_failing_tests": baseline}))
            base_arg = str(base)
        out = subprocess.run(  # nosec B603 - fixed argv: this interpreter + inline script from the workflow under test
            [sys.executable, "-I", "-c", _verdict_script(), str(log_path), exit_code, base_arg],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    return json.loads(out)


def _script() -> str:
    return COPY_RE.findall(WORKFLOW.read_text())[0]


def _run(entries: list[bytes], baseline: list[str] | None = None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        status = Path(tmp) / "s.z"
        status.write_bytes(b"".join(entries))
        base_arg = "-"
        if baseline is not None:
            base = Path(tmp) / "b.json"
            base.write_text(json.dumps({"paths": baseline}))
            base_arg = str(base)
        out = subprocess.run(  # nosec B603 - fixed argv: this interpreter + inline script from the workflow under test
            [sys.executable, "-I", "-c", _script(), str(status), str(Path(tmp) / "ws"), base_arg],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    return json.loads(out)


class ChangedSetParserTests(unittest.TestCase):
    def test_stage_copies_and_header_are_identical(self):
        text = WORKFLOW.read_text()
        copies = COPY_RE.findall(text)
        self.assertEqual(len(copies), STAGE_COPIES)
        self.assertEqual(len(set(copies)), 1)
        self.assertEqual(HEADER_RE.findall(text), [copies[0]])

    def test_claimed_set_text_is_identical_in_three_stages(self):
        # verify embeds the text inside a double-quoted YAML scalar, so its
        # quotes are escaped in the raw file; undo that before comparing.
        raw = CLAIMED_RE.findall(WORKFLOW.read_text())
        found = [" ".join(m.replace('\\"', '"').split()) for m in raw]
        self.assertEqual(len(found), 3)
        self.assertEqual(len(set(found)), 1)

    def test_verdict_text_is_identical_in_every_stage(self):
        found = set()
        for path, expected in VERDICT_COPIES.items():
            texts = _verdict_texts(path)
            self.assertEqual(len(texts), expected, path.name)
            found.update(texts)
        self.assertEqual(len(found), 1)

    def test_verdict_script_is_extractable_and_quote_safe(self):
        script = _verdict_script()
        self.assertTrue(script.startswith("import sys,re,json;"))
        self.assertNotIn("'", script)
        self.assertNotIn("{", script)

    def test_no_stage_judges_a_run_by_bare_fail_error_lines(self):
        # The verdict block itself names the forbidden pattern; strip it first.
        for path in (WORKFLOW, EXPAND_COVERAGE, BATCH_FIX_VERIFY):
            text = VERDICT_TEXT_RE.sub("", re.sub(r"^\s*# ?", "", path.read_text(), flags=re.M))
            self.assertNotRegex(text, r"every\s+`?FAIL:`?\s*/\s*`?ERROR:", path.name)
            self.assertNotRegex(text, r"`FAIL: \.\.\.` and `ERROR: \.\.\.`", path.name)
            self.assertNotRegex(text, r"grep[^\n]*\^ERROR", path.name)

    def test_parses_renames_keeps_both_paths_and_drops_noise(self):
        entries = [
            b"R  new name.py\0old name.py\0",
            b" M src/a.py\0",
            b"?? src/__pycache__/x.pyc\0",
            b"?? outputs/design.md\0",
            b"?? out/log.txt\0",
            b"?? base.txt\0",
            b"?? bin/tool\0",
        ]
        got = _run(entries, baseline=["base.txt"])
        self.assertEqual(got, {"paths": ["bin/tool", "new name.py", "old name.py", "src/a.py"]})

    def test_git_mv_of_unclaimed_file_reports_the_old_path(self):
        got = _run([b"R  src/moved.py\0src/unclaimed.py\0"])
        self.assertEqual(got, {"paths": ["src/moved.py", "src/unclaimed.py"]})

    def test_copy_keeps_only_the_new_path(self):
        # A copy leaves its source untouched, so the source is not a change.
        got = _run([b"C  src/copy.py\0src/orig.py\0 M src/a.py\0"])
        self.assertEqual(got, {"paths": ["src/a.py", "src/copy.py"]})

    def test_baseline_dirty_rename_source_is_subtracted(self):
        got = _run([b"R  a.py\0old.py\0"], baseline=["old.py"])
        self.assertEqual(got, {"paths": ["a.py"]})

    def test_empty_status_gives_empty_paths(self):
        self.assertEqual(_run([]), {"paths": []})


HDR = "FAIL: test_a (pkg.mod.C.test_a)"
ERR = "ERROR: test_b (pkg.mod.C.test_b)"
UNEXPECTED = "UNEXPECTED SUCCESS: test_u (pkg.mod.C.test_u)"


def _log(headers: list[str], status: str, ran: int | None = 5) -> str:
    lines = list(headers)
    if ran is not None:
        lines += ["-" * 70, f"Ran {ran} tests in 1.0s", ""]
    lines.append(status)
    return "\n".join(lines) + "\n"


class SuiteVerdictTests(unittest.TestCase):
    def test_ok_run_is_green(self):
        got = _verdict(_log([], "OK (skipped=2)"), "0", [])
        self.assertTrue(got["green"], got)
        self.assertEqual(got["ran"], 5)

    def test_failures_all_in_baseline_are_green(self):
        log = _log([HDR, ERR], "FAILED (failures=1, errors=1)")
        got = _verdict(log, "1", [HDR, ERR])
        self.assertTrue(got["green"], got)
        self.assertEqual(got["new"], [])

    def test_new_failure_is_red_and_accounted(self):
        log = _log([HDR, ERR], "FAILED (failures=1, errors=1)")
        got = _verdict(log, "1", [HDR])
        self.assertFalse(got["green"], got)
        self.assertEqual(got["new"], [ERR])
        self.assertTrue(got["accounted"])

    def test_unexpected_success_only_is_red(self):
        log = _log([UNEXPECTED], "FAILED (unexpected successes=1)")
        got = _verdict(log, "1", [HDR])
        self.assertFalse(got["green"], got)
        self.assertEqual(got["new"], [UNEXPECTED])

    def test_expected_failures_are_not_counted_as_failures(self):
        log = _log([HDR], "FAILED (failures=1, expected failures=3)")
        self.assertTrue(_verdict(log, "1", [HDR])["green"])

    def test_missing_ran_line_is_red_even_with_ok(self):
        got = _verdict(_log([], "OK", ran=None), "0", [])
        self.assertFalse(got["green"], got)
        self.assertEqual(got["ran"], 0)

    def test_zero_tests_is_red(self):
        self.assertFalse(_verdict(_log([], "OK", ran=0), "0", [])["green"])

    def test_crash_with_no_headers_is_red(self):
        log = _log([], "FAILED (errors=1)")
        got = _verdict(log, "1", [HDR])
        self.assertFalse(got["green"], got)
        self.assertFalse(got["accounted"])

    def test_header_count_mismatch_is_red(self):
        log = _log([HDR], "FAILED (failures=2)")
        self.assertFalse(_verdict(log, "1", [HDR])["green"])

    def test_ok_with_nonzero_exit_is_red(self):
        self.assertFalse(_verdict(_log([], "OK"), "1", [])["green"])

    def test_unrelated_stderr_error_line_beside_ok_is_green(self):
        log = "ERROR: layout must be a list with at least 2 items (dock + 1 page)\n" + _log(
            [], "OK"
        )
        got = _verdict(log, "0", [])
        self.assertTrue(got["green"], got)
        self.assertEqual(got["failing"], [])

    def test_no_baseline_means_every_header_is_new(self):
        log = _log([HDR], "FAILED (failures=1)")
        got = _verdict(log, "1", None)
        self.assertFalse(got["green"], got)
        self.assertEqual(got["failing"], [HDR])


class CoverageClassifierTests(unittest.TestCase):
    def test_copies_are_identical_and_gate_excluded_on_unreported(self):
        text = EXPAND_COVERAGE.read_text()
        copies = re.findall(r"\./bin/py -I -c '(import sys,json,re,fnmatch.*?)' ", text)
        self.assertEqual(len(copies), 2)
        self.assertEqual(len(set(copies)), 1)
        self.assertIn("excluded_by_config=f is None and any(", copies[0])
        self.assertIn('"--no-color","--no-ext-diff"', copies[0])


if __name__ == "__main__":
    unittest.main()
