"""Behavioral tests for the stdlib helper scripts under workflows/shared/scripts/
(changed-set parser, suite verdict, coverage classifier, oversized-file finder), plus structural pins
that every stage needing a helper invokes it by path and no inline copy remains.

The scripts are run as the stages run them: a fresh interpreter with ``-I`` and
positional arguments, JSON on stdout."""

import json
import re
import subprocess  # nosec B404 - test runs fixed argv: this interpreter, the script under test, git
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "workflows" / "shared" / "scripts"
WORKFLOW = REPO / "workflows" / "code" / "cli-expansion-build.yaml"
SHARED = REPO / "workflows" / "shared"
EXPAND_COVERAGE = SHARED / "expand-coverage.yaml"
BATCH_FIX_VERIFY = SHARED / "batch-fix-verify.yaml"
DECOMPOSE = SHARED / "decompose.yaml"
CONSOLIDATE_SCHEMA = REPO / "workflows" / "resume" / "consolidate-schema.yaml"
CLAIMED_RE = re.compile(r"CLAIMED SET \(canonical text.*?by definition\)\.", re.S)
VERDICT_TEXT_RE = re.compile(r"SUITE VERDICT \(workflows/shared/scripts/.*?is red\.", re.S)
INLINE_COPY_RE = re.compile(
    r"-c '(import sys,os,json;it=iter|import sys,re,json;t=open|import sys,json,re,fnmatch)"
)


def _run_script(name: str, args: list[str], cwd: Path | None = None) -> dict:
    out = subprocess.run(  # nosec B603 - fixed argv: this interpreter + a script in this repo
        [sys.executable, "-I", str(SCRIPTS / name), *args],
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
    ).stdout
    return json.loads(out)


def _stages(path: Path) -> dict[str, str]:
    stages = yaml.safe_load(path.read_text())["stages"]
    return {st["name"]: json.dumps(st) for st in stages}


class ChangedSetTests(unittest.TestCase):
    def _run(self, entries: list[bytes], baseline: list[str] | None = None) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            status = Path(tmp) / "s.z"
            status.write_bytes(b"".join(entries))
            base_arg = "-"
            if baseline is not None:
                base = Path(tmp) / "b.json"
                base.write_text(json.dumps({"paths": baseline}))
                base_arg = str(base)
            return _run_script("changed_set.py", [str(status), str(Path(tmp) / "ws"), base_arg])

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
        got = self._run(entries, baseline=["base.txt"])
        self.assertEqual(got, {"paths": ["bin/tool", "new name.py", "old name.py", "src/a.py"]})

    def test_git_mv_of_unclaimed_file_reports_the_old_path(self):
        got = self._run([b"R  src/moved.py\0src/unclaimed.py\0"])
        self.assertEqual(got, {"paths": ["src/moved.py", "src/unclaimed.py"]})

    def test_copy_keeps_only_the_new_path(self):
        # A copy leaves its source untouched, so the source is not a change.
        got = self._run([b"C  src/copy.py\0src/orig.py\0 M src/a.py\0"])
        self.assertEqual(got, {"paths": ["src/a.py", "src/copy.py"]})

    def test_baseline_dirty_rename_source_is_subtracted(self):
        got = self._run([b"R  a.py\0old.py\0"], baseline=["old.py"])
        self.assertEqual(got, {"paths": ["a.py"]})

    def test_empty_status_gives_empty_paths(self):
        self.assertEqual(self._run([]), {"paths": []})

    def _run_in_subdir(self, workspace_rel: str | None) -> dict:
        """Run from repo/sub with a repo-relative workspace; None = outside workspace."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "repo"
            sub = repo / "sub"
            sub.mkdir(parents=True)
            _git(repo, "init", "-q")
            status = Path(tmp) / "s.z"
            status.write_bytes(b"?? .work/ws/note.md\0?? src/a.py\0")
            ws = repo / workspace_rel if workspace_rel else Path(tmp) / "elsewhere" / ".work" / "ws"
            return _run_script("changed_set.py", [str(status), str(ws), "-"], cwd=sub)

    def test_workspace_inside_repo_is_dropped_when_run_from_subdirectory(self):
        got = self._run_in_subdir(".work/ws")
        self.assertEqual(got, {"paths": ["src/a.py"]})

    def test_workspace_outside_repo_drops_nothing_extra(self):
        got = self._run_in_subdir(None)
        self.assertEqual(got, {"paths": [".work/ws/note.md", "src/a.py"]})

    def test_wrong_argument_count_exits_2(self):
        proc = subprocess.run(  # nosec B603 - fixed argv: this interpreter + a script in this repo
            [sys.executable, "-I", str(SCRIPTS / "changed_set.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)


HDR = "FAIL: test_a (pkg.mod.C.test_a)"
ERR = "ERROR: test_b (pkg.mod.C.test_b)"
UNEXPECTED = "UNEXPECTED SUCCESS: test_u (pkg.mod.C.test_u)"


def _log(headers: list[str], status: str, ran: int | None = 5) -> str:
    lines = list(headers)
    if ran is not None:
        lines += ["-" * 70, f"Ran {ran} tests in 1.0s", ""]
    lines.append(status)
    return "\n".join(lines) + "\n"


def _verdict(log: str, exit_code: str, baseline: list[str] | None = None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        log_path = Path(tmp) / "run.log"
        log_path.write_text(log)
        base_arg = "-"
        if baseline is not None:
            base = Path(tmp) / "b.json"
            base.write_text(json.dumps({"baseline_failing_tests": baseline}))
            base_arg = str(base)
        return _run_script("suite_verdict.py", [str(log_path), exit_code, base_arg])


class SuiteVerdictTests(unittest.TestCase):
    def test_ok_run_is_green(self):
        got = _verdict(_log([], "OK (skipped=2)"), "0", [])
        self.assertTrue(got["green"], got)
        self.assertEqual(got["ran"], 5)
        self.assertEqual(got["reason"], "green")

    def test_failures_all_in_baseline_are_green(self):
        log = _log([HDR, ERR], "FAILED (failures=1, errors=1)")
        got = _verdict(log, "1", [HDR, ERR])
        self.assertTrue(got["green"], got)
        self.assertEqual(got["new"], [])
        self.assertEqual(got["reason"], "baseline-only failures")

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
        self.assertEqual(got["reason"], "no Ran N tests line")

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

    def test_exit_code_whitespace_is_stripped_before_comparing(self):
        for code in ("0\n", " 0 "):
            got = _verdict(_log([], "OK"), code, [])
            self.assertTrue(got["green"], (code, got))
            self.assertEqual(got["reason"], "green")

    def test_nonzero_empty_or_malformed_exit_code_is_red(self):
        for code in ("1\n", "", " ", "00"):
            got = _verdict(_log([], "OK"), code, [])
            self.assertFalse(got["green"], (code, got))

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


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # nosec B603 B607 - fixed git argv in a throwaway temp repo
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _cov_entry(executed: list[int], missing: list[int], pct: float) -> dict:
    return {
        "executed_lines": executed,
        "missing_lines": missing,
        "summary": {"percent_covered": pct},
    }


FIVE_LINES = "".join(f"x{i} = {i}\n" for i in range(1, 6))


class CoverageClassifierTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        _git(self.repo, "init", "-q")
        (self.repo / "mod.py").write_text(FIVE_LINES)
        (self.repo / "dropped.py").write_text(FIVE_LINES)
        (self.repo / ".coveragerc").write_text("[run]\nomit =\n    */__main__.py\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "base")
        self.base = _git(self.repo, "rev-parse", "HEAD")

    def _classify(self, cov: dict, targets: list[str], base: str | None = None) -> dict:
        (self.repo / "cov.json").write_text(json.dumps({"files": cov}))
        (self.repo / "targets.json").write_text(json.dumps({"targets": targets}))
        out = _run_script(
            "coverage_classify.py",
            ["cov.json", base or self.base, "targets.json"],
            cwd=self.repo,
        )
        return {row["path"]: row for row in out["files"]}

    def test_new_file_reports_whole_file_percent(self):
        (self.repo / "fresh.py").write_text(FIVE_LINES)
        rows = self._classify({"fresh.py": _cov_entry([1, 2, 3], [4, 5], 60.0)}, ["fresh.py"])
        row = rows["fresh.py"]
        self.assertTrue(row["new"])
        self.assertTrue(row["measured"])
        self.assertEqual(row["whole_pct"], 60.0)
        self.assertGreaterEqual(row["whole_pct"], 50)
        self.assertLess(row["whole_pct"], 80)

    def test_new_file_at_threshold_reports_full_percent(self):
        (self.repo / "fresh.py").write_text(FIVE_LINES)
        rows = self._classify({"fresh.py": _cov_entry([1, 2, 3, 4, 5], [], 100.0)}, ["fresh.py"])
        self.assertTrue(rows["fresh.py"]["new"])
        self.assertEqual(rows["fresh.py"]["whole_pct"], 100.0)

    def test_modified_file_with_changed_lines_covered_is_100(self):
        (self.repo / "mod.py").write_text(
            FIVE_LINES.replace("x4 = 4\nx5 = 5\n", "y4 = 4\ny5 = 5\n")
        )
        rows = self._classify({"mod.py": _cov_entry([4, 5], [1, 2, 3], 40.0)}, ["mod.py"])
        row = rows["mod.py"]
        self.assertFalse(row["new"])
        self.assertEqual(row["changed_executable"], 2)
        self.assertEqual(row["changed_pct"], 100.0)
        self.assertEqual(row["changed_missing"], [])
        self.assertEqual(row["whole_pct"], 40.0)

    def test_modified_file_with_changed_lines_uncovered_is_below_threshold(self):
        (self.repo / "mod.py").write_text(
            FIVE_LINES.replace("x4 = 4\nx5 = 5\n", "y4 = 4\ny5 = 5\n")
        )
        rows = self._classify({"mod.py": _cov_entry([1, 2, 3, 4], [5], 80.0)}, ["mod.py"])
        row = rows["mod.py"]
        self.assertEqual(row["changed_executable"], 2)
        self.assertEqual(row["changed_pct"], 50.0)
        self.assertEqual(row["changed_missing"], [5])

    def test_deleted_only_hunk_has_no_changed_lines(self):
        (self.repo / "dropped.py").write_text(FIVE_LINES.replace("x3 = 3\n", ""))
        rows = self._classify({"dropped.py": _cov_entry([], [1, 2, 3, 4], 0.0)}, ["dropped.py"])
        row = rows["dropped.py"]
        self.assertEqual(row["changed_executable"], 0)
        self.assertEqual(row["changed_missing"], [])
        self.assertEqual(row["changed_pct"], 100.0)

    def test_omit_pattern_on_unreported_file_is_excluded_by_config(self):
        rows = self._classify({}, ["pkg/__main__.py"])
        row = rows["pkg/__main__.py"]
        self.assertTrue(row["excluded_by_config"])
        self.assertFalse(row["measured"])
        self.assertIsNone(row["whole_pct"])

    def test_omit_pattern_on_reported_file_is_measured_not_excluded(self):
        rows = self._classify(
            {"pkg/__main__.py": _cov_entry([1, 2], [3], 66.7)}, ["pkg/__main__.py"]
        )
        row = rows["pkg/__main__.py"]
        self.assertFalse(row["excluded_by_config"])
        self.assertTrue(row["measured"])
        self.assertEqual(row["whole_pct"], 66.7)

    def test_changed_src_file_missing_from_coverage_is_unmeasured(self):
        (self.repo / "mod.py").write_text(FIVE_LINES + "x6 = 6\n")
        rows = self._classify({}, ["mod.py"])
        row = rows["mod.py"]
        self.assertFalse(row["excluded_by_config"])
        self.assertFalse(row["measured"])
        self.assertIsNone(row["changed_pct"])
        self.assertIsNone(row["changed_missing"])

    def test_no_baseline_falls_back_to_whole_file(self):
        (self.repo / "mod.py").write_text(FIVE_LINES.replace("x4 = 4\n", "y4 = 4\n"))
        rows = self._classify({"mod.py": _cov_entry([1, 2], [3, 4, 5], 40.0)}, ["mod.py"], base="-")
        row = rows["mod.py"]
        self.assertFalse(row["new"])
        self.assertEqual(row["whole_pct"], 40.0)
        self.assertEqual(row["changed_executable"], 0)

    def test_wrong_argument_count_exits_2(self):
        proc = subprocess.run(  # nosec B603 - fixed argv: this interpreter + a script in this repo
            [sys.executable, "-I", str(SCRIPTS / "coverage_classify.py"), "only-one"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)


class OversizedFilesTests(unittest.TestCase):
    """oversized_files.py: new/crossed files are split candidates, preexisting are report-only."""

    SRC, TEST = 10, 20  # thresholds used by every case

    def _repo(self, tmp: str, base_files: dict[str, int]) -> Path:
        repo = Path(tmp).resolve() / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        self._write(repo, base_files)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        return repo

    @staticmethod
    def _write(repo: Path, files: dict[str, int]) -> None:
        for rel, lines in files.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x = 1\n" * lines)

    def _report(self, repo: Path, base: str = "main") -> dict:
        return _run_script("oversized_files.py", [base, str(self.SRC), str(self.TEST)], cwd=repo)

    @staticmethod
    def _paths(entries: list[dict]) -> list[str]:
        return [e["path"] for e in entries]

    def test_new_file_over_threshold_is_a_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/a.py": 1})
            _git(repo, "checkout", "-q", "-b", "feature")  # BASE...HEAD needs HEAD past main
            self._write(repo, {"src/big.py": 12})
            _git(repo, "add", "src/big.py")
            _git(repo, "commit", "-q", "-m", "add")
            got = self._report(repo)
        self.assertEqual(
            got["split_candidates"],
            [
                {
                    "path": "src/big.py",
                    "kind": "source",
                    "lines": 12,
                    "base_lines": None,
                    "status": "new",
                }
            ],
        )
        self.assertEqual(got["report_only"], [])
        self.assertEqual(
            (got["base"], got["source_threshold"], got["test_threshold"]), ("main", 10, 20)
        )

    def test_file_that_grew_past_threshold_is_crossed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/grow.py": 5})
            self._write(repo, {"src/grow.py": 15})
            got = self._report(repo)  # uncommitted edit
        self.assertEqual(got["split_candidates"][0]["status"], "crossed")
        self.assertEqual(got["split_candidates"][0]["base_lines"], 5)
        self.assertEqual(got["split_candidates"][0]["lines"], 15)

    def test_preexisting_monster_is_report_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/monster.py": 30})
            self._write(repo, {"src/monster.py": 35})
            got = self._report(repo)
        self.assertEqual(got["split_candidates"], [])
        self.assertEqual(self._paths(got["report_only"]), ["src/monster.py"])
        self.assertEqual(got["report_only"][0]["status"], "preexisting")

    def test_file_at_threshold_counts_and_one_below_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/seed.py": 1})
            self._write(repo, {"src/exact.py": 10, "src/under.py": 9})
            got = self._report(repo)
        self.assertEqual(self._paths(got["split_candidates"]), ["src/exact.py"])
        self.assertEqual(got["checked"], 2)

    def test_untracked_file_is_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/seed.py": 1})
            self._write(repo, {"src/pkg/untracked.py": 11})
            got = self._report(repo)
        self.assertEqual(self._paths(got["split_candidates"]), ["src/pkg/untracked.py"])

    def test_unchanged_oversized_file_is_not_examined(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/untouched.py": 50, "src/seed.py": 1})
            self._write(repo, {"src/seed.py": 2})
            got = self._report(repo)
        self.assertEqual((got["split_candidates"], got["report_only"], got["checked"]), ([], [], 1))

    def test_tests_use_the_test_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/seed.py": 1})
            self._write(repo, {"tests/test_mid.py": 15, "tests/test_big.py": 21, "src/mid.py": 15})
            got = self._report(repo)
        by_path = {e["path"]: e for e in got["split_candidates"]}
        self.assertEqual(sorted(by_path), ["src/mid.py", "tests/test_big.py"])
        self.assertEqual(by_path["tests/test_big.py"]["kind"], "test")
        self.assertEqual(by_path["src/mid.py"]["kind"], "source")

    def test_non_python_other_roots_and_pycache_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/seed.py": 1})
            self._write(
                repo,
                {
                    "src/data.txt": 50,
                    "bin/tool.py": 50,
                    "docs/x.py": 50,
                    "src/__pycache__/m.py": 50,
                },
            )
            got = self._report(repo)
        self.assertEqual((got["split_candidates"], got["report_only"], got["checked"]), ([], [], 0))

    def test_deleted_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/gone.py": 30})
            (repo / "src" / "gone.py").unlink()
            got = self._report(repo)
        self.assertEqual((got["split_candidates"], got["report_only"], got["checked"]), ([], [], 0))

    def test_output_is_sorted_by_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/seed.py": 1})
            self._write(repo, {"src/z.py": 11, "src/a.py": 11, "src/m.py": 11})
            got = self._report(repo)
        self.assertEqual(self._paths(got["split_candidates"]), ["src/a.py", "src/m.py", "src/z.py"])

    def test_unresolvable_base_fails_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, {"src/seed.py": 1})
            self._write(repo, {"src/big.py": 50})
            proc = subprocess.run(  # nosec B603 - fixed argv: this interpreter + a script in this repo
                [
                    sys.executable,
                    "-I",
                    str(SCRIPTS / "oversized_files.py"),
                    "no-such-ref",
                    "10",
                    "20",
                ],
                capture_output=True,
                text=True,
                cwd=repo,
            )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("no-such-ref", proc.stderr)

    def test_bad_argv_exits_2(self):
        for argv in ([], ["main", "10"], ["main", "ten", "20"]):
            with self.subTest(argv=argv):
                proc = subprocess.run(  # nosec B603 - fixed argv: this interpreter + a script in this repo
                    [sys.executable, "-I", str(SCRIPTS / "oversized_files.py"), *argv],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn("usage:", proc.stderr)


class HelperReferenceTests(unittest.TestCase):
    """Each stage that needs a helper names its script path; no inline copy remains."""

    EXPECTED = {
        WORKFLOW: {
            "prepare-branch": ("changed_set", "suite_verdict"),
            "integration-review": ("changed_set",),
            "green-suite": ("changed_set", "suite_verdict"),
            "write-changed-files": ("changed_set",),
            "checkpoint-commit": ("changed_set",),
            "commit-review-fixes": ("changed_set",),
            "verify": ("suite_verdict",),
        },
        EXPAND_COVERAGE: {
            "identify-gaps": ("suite_verdict", "coverage_classify"),
            "verify-coverage": ("suite_verdict", "coverage_classify"),
            "coverage-gate": ("suite_verdict",),
        },
        BATCH_FIX_VERIFY: {"verify-fixes": ("suite_verdict",)},
        DECOMPOSE: {
            "find-oversized": ("oversized_files",),
            "decompose": ("oversized_files", "suite_verdict"),
        },
    }

    def test_every_stage_references_its_helper_by_path(self):
        for path, expected in self.EXPECTED.items():
            stages = _stages(path)
            for stage, helpers in expected.items():
                for helper in helpers:
                    with self.subTest(file=path.name, stage=stage, helper=helper):
                        self.assertIn(
                            f"./bin/py -I workflows/shared/scripts/{helper}.py", stages[stage]
                        )

    def test_helper_scripts_exist(self):
        for name in ("changed_set", "suite_verdict", "coverage_classify", "oversized_files"):
            self.assertTrue((SCRIPTS / f"{name}.py").is_file(), name)

    def test_no_inline_copy_remains_in_any_workflow(self):
        for path in (REPO / "workflows").rglob("*.yaml"):
            with self.subTest(path=str(path.relative_to(REPO))):
                self.assertIsNone(INLINE_COPY_RE.search(path.read_text()))

    def test_claimed_set_text_is_identical_in_three_stages(self):
        # verify embeds the text inside a double-quoted YAML scalar, so its
        # quotes are escaped in the raw file; undo that before comparing.
        raw = CLAIMED_RE.findall(WORKFLOW.read_text())
        found = [" ".join(m.replace('\\"', '"').split()) for m in raw]
        self.assertEqual(len(found), 3)
        self.assertEqual(len(set(found)), 1)

    def test_no_stage_judges_a_run_by_bare_fail_error_lines(self):
        # The verdict block itself names the forbidden pattern; strip it first.
        for path in (WORKFLOW, EXPAND_COVERAGE, BATCH_FIX_VERIFY):
            text = VERDICT_TEXT_RE.sub("", re.sub(r"^\s*# ?", "", path.read_text(), flags=re.M))
            self.assertNotRegex(text, r"every\s+`?FAIL:`?\s*/\s*`?ERROR:", path.name)
            self.assertNotRegex(text, r"`FAIL: \.\.\.` and `ERROR: \.\.\.`", path.name)
            self.assertNotRegex(text, r"grep[^\n]*\^ERROR", path.name)


class CoverageGatePlacementTests(unittest.TestCase):
    def test_fragment_owns_a_failing_gate_after_verify(self):
        stages = yaml.safe_load(EXPAND_COVERAGE.read_text())["stages"]
        gate = next(s for s in stages if s["name"] == "coverage-gate")
        self.assertEqual(gate["depends_on"], ["verify-coverage"])
        self.assertTrue(gate["required"])
        self.assertEqual(gate["writes_to"], ["outputs/coverage/coverage-gate.json"])

    def test_cli_build_has_no_own_gate_and_depends_on_the_fragments(self):
        stages = {s["name"]: s for s in yaml.safe_load(WORKFLOW.read_text())["stages"]}
        self.assertNotIn("coverage-gate", stages)
        self.assertEqual(stages["checkpoint-commit"]["depends_on"], ["cov-coverage-gate"])
        self.assertNotIn("outputs/coverage-gate.json", WORKFLOW.read_text())

    def test_consolidate_schema_chains_review_after_the_gate(self):
        text = CONSOLIDATE_SCHEMA.read_text()
        self.assertRegex(text, r"prefix: cr\n\s+depends_on: \[cov-coverage-gate\]")

    def test_expand_coverage_files_runs_its_suite_in_the_background(self):
        stages = _stages(EXPAND_COVERAGE)
        step = stages["expand-coverage-files"]
        self.assertIn("fix-run-exit.txt", step)
        self.assertNotIn("use `timeout: 600000` on the Bash call", step)


def _stage(path: Path, name: str) -> dict:
    return next(s for s in yaml.safe_load(path.read_text())["stages"] if s["name"] == name)


def _criterion(path: Path, stage: str, prefix: str) -> str:
    criteria = _stage(path, stage)["validation"]["criteria"]
    return next(c for c in criteria if c.startswith(prefix))


class ReviewFixPromptPinTests(unittest.TestCase):
    def test_coverage_gate_flaky_only_needs_accounted_nonempty_new(self):
        desc = _stage(EXPAND_COVERAGE, "coverage-gate")["description"]
        self.assertIn("FLAKY-ONLY", desc)
        self.assertIn('"accounted" true AND "new" is non-empty AND every id in', desc)
        self.assertIn('An empty "new" never qualifies', desc)

    def test_coverage_gate_exit_codes_check_defers_to_flaky_only_definition(self):
        desc = _stage(EXPAND_COVERAGE, "coverage-gate")["description"]
        para = desc[desc.index("3. exit_codes:") : desc.index("4. tests_ok:")]
        self.assertIn("the FLAKY-ONLY condition defined", para)
        self.assertNotIn('every id in its "new" list is recorded', para)

    def test_verify_make_test_retries_new_failing_ids_from_all_flaky_sources(self):
        crit = _criterion(WORKFLOW, "verify", "`make test` is green")
        self.assertIn("Before a red verdict becomes a finding", crit)
        self.assertIn("re-run only those ids once", crit)
        self.assertIn("a red verdict is a CRITICAL finding", crit)
        for source in ("green-suite.json", "coverage-verified.json", "fixes-verified.json"):
            self.assertIn(source, crit.split("flaky_tests recorded by")[-1])

    def test_verify_reports_autofixed_files_as_a_minor_warning(self):
        crit = _criterion(WORKFLOW, "verify", "Autofix warning")
        self.assertIn("severity minor, never critical", crit)
        self.assertIn("autofixed_files", crit)

    def test_human_gate_names_fixes_verified_flaky_tests_and_autofixed_files(self):
        desc = _stage(WORKFLOW, "human-gate")["description"]
        self.assertIn("flaky_tests", desc)
        self.assertIn("validation/fixes-verified.json", desc)
        self.assertIn("autofixed_files", desc)

    def test_fix_verify_retries_new_failing_ids_before_the_targeted_fix(self):
        desc = _stage(BATCH_FIX_VERIFY, "verify-fixes")["description"]
        step2 = desc[desc.index("Step 2") : desc.index("Step 3")]
        retry = step2.index("./bin/py -m unittest ID1 ID2")
        fix = step2.index("Apply a minimal targeted fix")
        self.assertLess(retry, fix)
        self.assertIn('"flaky_tests"', step2)
        self.assertIn("fixes-verified.json", step2)

    def test_fix_verify_drops_the_single_targeted_retry_wording(self):
        text = BATCH_FIX_VERIFY.read_text()  # includes the header comment
        for old in ("single targeted retry", "targeted retry on failure"):
            self.assertNotIn(old, text)


if __name__ == "__main__":
    unittest.main()
