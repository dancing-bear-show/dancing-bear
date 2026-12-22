"""guard-contract.test.sh cleanup, exercised from a throwaway checkout.

Split out of the guard-hook wrapper (see ``test_guard_hooks_suites.py`` for why the
shell suites run under unittest discovery at all, and why a missing ``jq`` or
``bash`` FAILS rather than skips). These tests plant blockers and foreign links in
a temp copy of the hooks tree, so they never touch the real repo root.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs trusted in-repo shell suites
import tempfile
import unittest
from pathlib import Path

from tests.fixtures import repo_root
from tests.infra.guard_hooks_helpers import HOOKS_DIR, _missing_tool


class TestGuardContractCleanupHermetic(unittest.TestCase):
    """guard-contract.test.sh cleanup, run from a throwaway checkout.

    The suite links repo-root names at src/, so its cleanup is what keeps a real
    checkout tidy. These run it from a copy of the hooks tree at a path WITH A
    SPACE, in a temp dir, so they can plant blockers and foreign links without
    touching the real repo root. Case verdicts differ in the stub checkout (it has
    no real repo files); only what the suite leaves behind is asserted.
    """

    def setUp(self) -> None:
        missing = _missing_tool()
        self.assertIsNone(missing, msg=f"{missing} is required to run the hook suite")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name).resolve() / "my repo"
        (self.repo / "src" / "mail").mkdir(parents=True)
        (self.repo / "src" / "mail" / "cli.py").write_text("", encoding="utf-8")
        shutil.copytree(HOOKS_DIR, self.repo / ".claude" / "hooks")
        # The suite parses its contract with the checkout's .venv python (PyYAML),
        # falling back to python3 on PATH. Give the copy the real checkout's venv,
        # as a real checkout would have; without it a system python3 lacking
        # PyYAML (Homebrew's) fails the suite before any case runs. CI has no
        # .venv and installs PyYAML into python3, so nothing is linked there.
        venv = repo_root() / ".venv"
        if venv.is_dir():
            (self.repo / ".venv").symlink_to(venv, target_is_directory=True)

    def _run_suite(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # nosec B603 B607 - trusted in-repo script, see TestGuardHookSuites
            ["bash", str(self.repo / ".claude" / "hooks" / "tests" / "guard-contract.test.sh")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(self.repo),
            timeout=180,
        )

    def _left_behind(self) -> list[str]:
        fixture = {".claude", "src", ".venv"}  # created by setUp, not by the suite
        return sorted(p.name for p in self.repo.iterdir() if p.name not in fixture)

    def test_cleanup_survives_a_space_in_the_checkout_path(self) -> None:
        """Space-joined bookkeeping split `/tmp/my repo/analysis` into pieces that
        matched nothing, so every link and directory survived a normal run."""
        self._run_suite()
        self.assertEqual(self._left_behind(), [])

    def test_setup_failure_under_a_spaced_path_leaves_nothing(self) -> None:
        (self.repo / "stages").mkdir()
        (self.repo / "stages" / "srclink").write_text("not a symlink\n", encoding="utf-8")
        proc = self._run_suite()
        self.assertEqual(proc.returncode, 1, msg=proc.stderr)
        self.assertIn("already exists and is not a symlink", proc.stderr)
        (self.repo / "stages" / "srclink").unlink()
        (self.repo / "stages").rmdir()
        self.assertEqual(self._left_behind(), [])

    def test_a_foreign_symlink_is_neither_replaced_nor_deleted(self) -> None:
        """A symlink the run did not create must survive: `ln -sfn` replaced it,
        and recording it before creation let cleanup delete it."""
        foreign = self.repo / "analysis" / "srclink"
        foreign.parent.mkdir()
        foreign.symlink_to("/nonexistent/someone-elses-target")
        proc = self._run_suite()
        self.assertEqual(proc.returncode, 1, msg=proc.stderr)
        self.assertIn("Refusing to replace a link this run did not create", proc.stderr)
        self.assertTrue(foreign.is_symlink(), msg="the foreign link was deleted")
        self.assertEqual(os.readlink(foreign), "/nonexistent/someone-elses-target")
        foreign.unlink()
        foreign.parent.rmdir()
        self.assertEqual(self._left_behind(), [])

    def test_a_matching_leftover_link_is_reused_and_left_as_found(self) -> None:
        """An identical link (a previous run's leftover) is reused, not recorded:
        the run removes only what it created, so the snapshot is unchanged."""
        leftover = self.repo / "analysis" / "srclink"
        leftover.parent.mkdir()
        leftover.symlink_to(self.repo / "src")
        proc = self._run_suite()
        self.assertNotIn("FATAL", proc.stderr)
        self.assertTrue(leftover.is_symlink(), msg="a link this run did not create was deleted")
        self.assertEqual(self._left_behind(), ["analysis"])


if __name__ == "__main__":
    unittest.main()
