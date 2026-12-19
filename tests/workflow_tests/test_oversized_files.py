"""Behavioral tests for workflows/shared/scripts/oversized_files.py.

The script is run as the decompose stages run it: a fresh interpreter with ``-I``
and positional arguments, JSON on stdout, inside a throwaway git repo."""

import json
import subprocess  # nosec B404 - test runs fixed argv: this interpreter, the script under test, git
import sys
import tempfile
import unittest
from pathlib import Path

from tests.workflow_tests.test_workflow_shared_scripts import SCRIPTS, _git, _run_script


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

    def _report(self, repo: Path, base: str = "main", *extra: str) -> dict:
        args = [base, str(self.SRC), str(self.TEST), *extra]
        return _run_script("oversized_files.py", args, cwd=repo)

    @staticmethod
    def _run_raw(repo: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 - fixed argv: this interpreter + a script in this repo
            [sys.executable, "-I", str(SCRIPTS / "oversized_files.py"), *args],
            capture_output=True,
            text=True,
            cwd=repo,
        )

    def _stacked_repo(self, tmp: str) -> tuple[Path, str]:
        """Parent commit adds big.py (12 lines); the run then grows it to 14.

        Against main big.py is new; against the parent commit it is preexisting.
        """
        repo = self._repo(tmp, {"src/seed.py": 1})
        _git(repo, "checkout", "-q", "-b", "feature")
        self._write(repo, {"src/big.py": 12})
        _git(repo, "add", "src/big.py")
        _git(repo, "commit", "-q", "-m", "parent work")
        baseline = _git(repo, "rev-parse", "HEAD")
        self._write(repo, {"src/big.py": 14})
        return repo, baseline

    @staticmethod
    def _branch_json(repo: Path, content: str) -> str:
        path = repo / "branch.json"
        path.write_text(content)
        return str(path)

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

    def test_branch_json_baseline_wins_over_base_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, baseline = self._stacked_repo(tmp)
            with_json = self._report(
                repo, "main", self._branch_json(repo, json.dumps({"baseline_head": baseline}))
            )
            without = self._report(repo, "main", "-")
        self.assertEqual(without["split_candidates"][0]["status"], "new")
        self.assertEqual(without["report_only"], [])
        self.assertEqual(with_json["split_candidates"], [])
        self.assertEqual(self._paths(with_json["report_only"]), ["src/big.py"])
        self.assertEqual(with_json["report_only"][0]["status"], "preexisting")
        self.assertEqual(with_json["report_only"][0]["base_lines"], 12)
        self.assertEqual((with_json["base"], with_json["base_source"]), (baseline, "branch.json"))

    def test_dash_and_three_arg_calls_use_base_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = self._stacked_repo(tmp)
            dash = self._report(repo, "main", "-")
            three = self._report(repo, "main")
        for got in (dash, three):
            self.assertEqual((got["base"], got["base_source"]), ("main", "param"))
            self.assertEqual(self._paths(got["split_candidates"]), ["src/big.py"])

    def test_missing_branch_json_file_uses_base_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = self._stacked_repo(tmp)
            got = self._report(repo, "main", str(repo / "absent.json"))
        self.assertEqual((got["base"], got["base_source"]), ("main", "param"))
        self.assertEqual(got["split_candidates"][0]["status"], "new")

    def test_branch_json_without_usable_baseline_head_uses_base_ref(self):
        for content in ("{}", '{"baseline_head": ""}', '{"baseline_head": null}', '{"other": 1}'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as tmp:
                repo, _ = self._stacked_repo(tmp)
                got = self._report(repo, "main", self._branch_json(repo, content))
                self.assertEqual((got["base"], got["base_source"]), ("main", "param"))
                self.assertEqual(got["split_candidates"][0]["status"], "new")

    def test_invalid_branch_json_fails_without_fallback(self):
        for content in ("not json", "", "[1, 2]", '{"baseline_head": 5}'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as tmp:
                repo, _ = self._stacked_repo(tmp)
                path = self._branch_json(repo, content)
                proc = self._run_raw(repo, "main", "10", "20", path)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
                self.assertIn("branch.json", proc.stderr)

    def test_unresolvable_baseline_head_fails_without_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = self._stacked_repo(tmp)
            path = self._branch_json(repo, json.dumps({"baseline_head": "no-such-sha"}))
            proc = self._run_raw(repo, "main", "10", "20", path)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("no-such-sha", proc.stderr)

    def test_bad_argv_exits_2(self):
        for argv in ([], ["main", "10"], ["main", "ten", "20"], ["main", "10", "20", "-", "x"]):
            with self.subTest(argv=argv):
                proc = subprocess.run(  # nosec B603 - fixed argv: this interpreter + a script in this repo
                    [sys.executable, "-I", str(SCRIPTS / "oversized_files.py"), *argv],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn("usage:", proc.stderr)
