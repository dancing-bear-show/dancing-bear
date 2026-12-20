"""Tests for bin/mypy_ratchet.py — the mypy changed-files gate and ratchet.

The gate's whole value is that it fails when it should. The failure mode that
matters is not a crash but a *false clean*: a run that checked nothing, or
output that could not be parsed, reported as a pass. Those paths get the most
attention here.

bin/ is not a package, so the module is loaded by path.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest import TestCase, main, mock

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = REPO_ROOT / "bin" / "mypy_ratchet.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("mypy_ratchet", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mr = _load_module()


class ParseTotalTests(TestCase):
    """The summary line is the only trustworthy error count in mypy's output."""

    def test_parses_plural_summary(self):
        self.assertEqual(
            mr._parse_total("Found 445 errors in 122 files (checked 514 source files)"),
            445,
        )

    def test_parses_singular_summary(self):
        # `Found 1 error in 1 file` — no trailing 's' on either noun.
        self.assertEqual(mr._parse_total("Found 1 error in 1 file (checked 3 source files)"), 1)

    def test_success_line_is_zero(self):
        self.assertEqual(mr._parse_total("Success: no issues found in 6 source files"), 0)

    def test_missing_summary_raises_rather_than_returning_zero(self):
        """A crashed mypy must never read as a clean run.

        This is the single most likely way the ratchet lands broken: if an
        unparseable run counted as zero errors, every subsequent comparison
        would pass and the gate would be permanently disarmed.
        """
        with self.assertRaises(mr.MypyInvocationError):
            mr._parse_total("Traceback (most recent call last):\n  INTERNAL ERROR")

    def test_notes_only_output_raises(self):
        with self.assertRaises(mr.MypyInvocationError):
            mr._parse_total("src/x.py:1: note: some context")

    def test_empty_output_raises(self):
        with self.assertRaises(mr.MypyInvocationError):
            mr._parse_total("")


class ErrorsByFileTests(TestCase):
    def test_counts_errors_and_excludes_notes(self):
        output = (
            "src/a.py:1: error: bad\n"
            "src/a.py:2: note: contextual detail\n"
            "src/b.py:9:4: error: worse\n"
            "Found 2 errors in 2 files (checked 2 source files)\n"
        )
        self.assertEqual(mr._errors_by_file(output), {"src/a.py": 1, "src/b.py": 1})

    def test_handles_column_qualified_positions(self):
        self.assertEqual(mr._errors_by_file("src/a.py:3:17: error: x"), {"src/a.py": 1})


class PackageGroupingTests(TestCase):
    def test_src_paths_group_by_package(self):
        self.assertEqual(mr._package_of("src/telemetry/cli.py"), "telemetry")

    def test_non_src_paths_group_by_top_level_dir(self):
        self.assertEqual(mr._package_of("tests/mail_tests/fixtures.py"), "tests")
        self.assertEqual(mr._package_of("bin/mypy_ratchet.py"), "bin")

    def test_aggregates_counts(self):
        counts = {
            "src/core/a.py": 2,
            "src/core/b.py": 3,
            "src/wifi/c.py": 1,
        }
        self.assertEqual(mr._packages(counts), {"core": 5, "wifi": 1})


class IsCheckableTests(TestCase):
    def test_rejects_non_python(self):
        self.assertFalse(mr._is_checkable("src/core/data.yaml"))

    def test_rejects_paths_outside_checked_roots(self):
        self.assertFalse(mr._is_checkable("docs/notes.py"))

    def test_rejects_deleted_file(self):
        """A deleted path is still in the diff but would break the invocation."""
        self.assertFalse(mr._is_checkable("src/core/does_not_exist_xyz.py"))

    def test_accepts_existing_source_file(self):
        self.assertTrue(mr._is_checkable("bin/mypy_ratchet.py"))


class ChangedFilesTests(TestCase):
    """The diff must union committed and working-tree changes."""

    def test_unresolvable_base_is_a_hard_error(self):
        """A bad base ref must not quietly degrade to a working-tree scan."""
        with mock.patch.object(mr, "_rev_exists", return_value=False):
            with self.assertRaises(mr.MypyInvocationError) as ctx:
                mr._changed_files("no-such-ref")
        self.assertIn("fetch-depth", str(ctx.exception))

    def test_unions_committed_diff_with_working_tree(self):
        """Staged work must be checked even when the committed diff is non-empty.

        Taking the diff alone and only falling back when empty means that on any
        branch with a commit, uncommitted work is silently skipped — a pass
        while the new code goes unchecked.
        """

        def fake_git(*args):
            if args[0] == "diff":
                return "bin/mypy_ratchet.py\n"
            if args[0] == "status":
                return " M tests/infra/test_mypy_ratchet.py\n"
            return ""

        with mock.patch.object(mr, "_rev_exists", return_value=True):
            with mock.patch.object(mr, "_git", side_effect=fake_git):
                files, source = mr._changed_files("main")

        self.assertIn("bin/mypy_ratchet.py", files)
        self.assertIn("tests/infra/test_mypy_ratchet.py", files)
        self.assertIn("working tree", source)

    def test_rename_uses_destination_path(self):
        def fake_git(*args):
            if args[0] == "status":
                return "R  bin/old.py -> bin/mypy_ratchet.py\n"
            return ""

        with mock.patch.object(mr, "_rev_exists", return_value=True):
            with mock.patch.object(mr, "_git", side_effect=fake_git):
                files, _ = mr._changed_files("main")

        self.assertEqual(files, ["bin/mypy_ratchet.py"])

    def test_empty_diff_reports_no_files(self):
        with mock.patch.object(mr, "_rev_exists", return_value=True):
            with mock.patch.object(mr, "_git", return_value=""):
                files, _ = mr._changed_files("main")
        self.assertEqual(files, [])


class BaselineTests(TestCase):
    def test_committed_baseline_is_valid_and_self_consistent(self):
        """The shipped baseline must parse and its packages must sum to total."""
        with mr.BASELINE_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)

        self.assertIn("total", data)
        self.assertIn("packages", data)
        self.assertIn("legacy_files", data)
        self.assertEqual(
            sum(data["packages"].values()),
            data["total"],
            "per-package counts must sum to the recorded total",
        )
        self.assertEqual(data["roots"], list(mr.CHECKED_ROOTS))

    def test_missing_baseline_raises(self):
        with mock.patch.object(mr, "BASELINE_PATH", Path("/nonexistent/baseline.json")):
            with self.assertRaises(mr.MypyInvocationError):
                mr._load_baseline()


class RatchetPlatformTests(TestCase):
    """The ratchet enforces strictly on the baseline platform, not elsewhere.

    macOS and Linux legitimately produce different counts for the same tree:
    rumps is pinned darwin-only, so the menubar tests are analysed on one and
    absent on the other. Failing a macOS developer's build over that would train
    people to ignore the gate.
    """

    BASE = {"total": 100, "packages": {"core": 10, "mail": 5}, "legacy_files": []}

    @staticmethod
    def _output(core: int, mail: int) -> str:
        lines = [f"src/core/f{i}.py:1: error: x" for i in range(core)]
        lines += [f"src/mail/g{i}.py:1: error: x" for i in range(mail)]
        total = core + mail
        lines.append(f"Found {total} errors in {total} files (checked 20 source files)")
        return "\n".join(lines)

    def _run(self, platform: str, output: str) -> int:
        import argparse

        with (
            mock.patch.object(mr, "_load_baseline", return_value=self.BASE),
            mock.patch.object(mr, "_run_mypy", return_value=output),
            mock.patch.object(sys, "platform", platform),
        ):
            return mr.cmd_ratchet(argparse.Namespace())

    def test_regression_fails_on_baseline_platform(self):
        self.assertEqual(self._run("linux", self._output(core=12, mail=5)), 1)

    def test_regression_is_deferred_off_baseline_platform(self):
        """Not a pass claim — it reports the delta and defers to CI."""
        self.assertEqual(self._run("darwin", self._output(core=12, mail=5)), 0)

    def test_matching_counts_pass_on_baseline_platform(self):
        self.assertEqual(self._run("linux", self._output(core=10, mail=5)), 0)

    def test_improvement_passes_and_does_not_rewrite_baseline(self):
        before = mr.BASELINE_PATH.read_bytes()
        self.assertEqual(self._run("linux", self._output(core=8, mail=5)), 0)
        self.assertEqual(
            mr.BASELINE_PATH.read_bytes(),
            before,
            "the ratchet must never rewrite the baseline itself",
        )


class MypyOutputGuardTests(TestCase):
    def test_silent_mypy_run_raises(self):
        """No output at all cannot be interpreted as success."""
        completed = mock.Mock(stdout="", stderr="", returncode=0)
        with mock.patch.object(mr.subprocess, "run", return_value=completed):
            with self.assertRaises(mr.MypyInvocationError):
                mr._run_mypy(["src"], cache_dir=Path("c"))


class CacheIsolationTests(TestCase):
    """`changed` must never share an incremental cache with a full-scope run.

    A partial-scope cache reused by a repo-wide run mis-resolves import cycles
    and reports spurious attr-defined errors.
    """

    OK = "Success: no issues found in 1 source file"
    BASE = {"total": 0, "packages": {}, "legacy_files": []}

    def _changed(self) -> tuple[int, list[Path], list[bool]]:
        import argparse

        seen: list[Path] = []
        existed: list[bool] = []

        def fake(paths, *, cache_dir):
            seen.append(Path(cache_dir))
            existed.append(Path(cache_dir).is_dir())
            return self.OK

        with (
            mock.patch.object(mr, "_changed_files", return_value=(["src/a.py"], "test")),
            mock.patch.object(mr, "_load_baseline", return_value=self.BASE),
            mock.patch.object(mr, "_run_mypy", side_effect=fake),
        ):
            rc = mr.cmd_changed(argparse.Namespace(base="origin/main"))
        return rc, seen, existed

    def _full(self, name: str) -> list[Path]:
        import argparse

        seen: list[Path] = []

        def fake(paths, *, cache_dir):
            seen.append(Path(cache_dir))
            return self.OK

        with (
            mock.patch.object(mr, "_load_baseline", return_value=self.BASE),
            mock.patch.object(mr, "_run_mypy", side_effect=fake),
            mock.patch.object(mr, "_write_baseline"),
        ):
            getattr(mr, name)(argparse.Namespace())
        return seen

    def test_changed_uses_throwaway_cache_removed_afterwards(self):
        _, seen, existed = self._changed()
        (cache,) = seen
        self.assertTrue(existed[0], "cache dir must exist while mypy runs")
        self.assertFalse(cache.exists(), "throwaway cache must be cleaned up")
        self.assertNotEqual(cache, mr.FULL_RUN_CACHE_DIR)
        self.assertNotEqual(cache, REPO_ROOT / ".mypy_cache")

    def test_ratchet_uses_dedicated_full_run_cache(self):
        self.assertEqual(self._full("cmd_ratchet"), [mr.FULL_RUN_CACHE_DIR])

    def test_update_baseline_uses_dedicated_full_run_cache(self):
        self.assertEqual(self._full("cmd_update_baseline"), [mr.FULL_RUN_CACHE_DIR])

    def test_changed_and_full_cache_dirs_differ(self):
        """The invariant that prevents the poisoned-cache false failure."""
        _, seen, _ = self._changed()
        self.assertNotIn(mr.FULL_RUN_CACHE_DIR, seen)
        self.assertNotEqual(seen[0], mr.FULL_RUN_CACHE_DIR)

    def test_run_mypy_passes_cache_dir_flag(self):
        completed = mock.Mock(stdout=self.OK, stderr="", returncode=0)
        with mock.patch.object(mr.subprocess, "run", return_value=completed) as run:
            mr._run_mypy(["src"], cache_dir=Path("/x/cache"))
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("--cache-dir") + 1], "/x/cache")


class WarnUnusedIgnoresTests(TestCase):
    def test_pyproject_enables_warn_unused_ignores(self):
        """Stale `# type: ignore` must fail the gates; a revert is caught here."""
        import tomllib

        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
        self.assertIs(data["tool"]["mypy"].get("warn_unused_ignores"), True)

    def test_mypy_cmd_does_not_disable_it(self):
        self.assertNotIn("--no-warn-unused-ignores", mr._mypy_cmd())


class MypyPathTests(TestCase):
    def test_pyproject_resolves_first_party_imports_from_src(self):
        """`changed` passes only some files; without mypy_path, src imports become Any."""
        import tomllib

        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
        # Anchored to the config file, not the cwd: a bare "src" resolves nothing
        # when mypy is run from another directory.
        self.assertEqual(data["tool"]["mypy"].get("mypy_path"), "$MYPY_CONFIG_FILE_DIR/src")


class CliTests(TestCase):
    def test_requires_a_subcommand(self):
        with self.assertRaises(SystemExit):
            mr.main([])

    def test_invocation_error_exits_two(self):
        """A broken invocation is distinct from a type-error failure (1)."""
        with mock.patch.object(mr, "cmd_ratchet", side_effect=mr.MypyInvocationError("boom")):
            self.assertEqual(mr.main(["ratchet"]), 2)


if __name__ == "__main__":
    main()
