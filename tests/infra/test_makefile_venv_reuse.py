"""`make venv` reuses a usable .venv (dir or symlink) and rebuilds a missing/broken one.

Regression: `python -m venv` on a symlinked .venv (agent worktrees) fails with
"Unable to create directory", so every venv-dependent target (deadcode,
typecheck-changed, test) died. PYTHON=false stands in for a failing build.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKE = shutil.which("make") or "make"


def _make_venv(root: Path, name: str = ".venv") -> Path:
    venv = root / name
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").symlink_to(sys.executable)
    return venv


@unittest.skipUnless(shutil.which("make"), "make not installed")
class MakefileVenvReuseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        shutil.copy(REPO_ROOT / "Makefile", self.root / "Makefile")

    def _venv(self, *extra: str) -> subprocess.CompletedProcess[str]:
        # PYTHON=false: any attempt to build a venv fails, so success == reuse.
        return subprocess.run(  # nosec B603 - fixed argv, no untrusted input
            [MAKE, "venv", "PYTHON=false", *extra],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_reuses_real_venv_dir(self) -> None:
        _make_venv(self.root)
        proc = self._venv("VENV_CHECK=pass")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("reusing .venv", proc.stdout)

    def test_reuses_symlinked_venv(self) -> None:
        target = _make_venv(self.root, "elsewhere")
        (self.root / ".venv").symlink_to(target)
        proc = self._venv("VENV_CHECK=pass")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("reusing .venv", proc.stdout)

    def test_missing_venv_attempts_build(self) -> None:
        proc = self._venv()
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("reusing", proc.stdout)

    def test_broken_venv_attempts_rebuild(self) -> None:
        _make_venv(self.root)
        proc = self._venv("VENV_CHECK=raise SystemExit(1)")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("reusing", proc.stdout)


@unittest.skipUnless(shutil.which("make"), "make not installed")
class MakefileDevDepsTests(unittest.TestCase):
    """dev-deps never pip-installs through a symlinked venv (it would re-point the
    owning checkout's editable install at this one)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        shutil.copy(REPO_ROOT / "Makefile", self.root / "Makefile")
        self.pip_log = self.root / "pip.log"

    def _venv_with_fake_pip(self, name: str = ".venv") -> Path:
        venv = _make_venv(self.root, name)
        pip = venv / "bin" / "pip"
        pip.write_text(f'#!/bin/sh\necho "$@" >> {self.pip_log}\n')
        pip.chmod(0o755)
        return venv

    def _deadcode(self, dev_check: str) -> subprocess.CompletedProcess[str]:
        # Return code is not asserted for the success paths: after dev-deps the
        # real vulture run may fail under the test interpreter. Only the pip
        # side effect matters.
        return subprocess.run(  # nosec B603 - fixed argv, no untrusted input
            [MAKE, "deadcode", "PYTHON=false", "VENV_CHECK=pass", f"DEV_CHECK={dev_check}"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_symlinked_venv_with_dev_tools_runs_no_pip(self) -> None:
        target = self._venv_with_fake_pip("elsewhere")
        (self.root / ".venv").symlink_to(target)
        self._deadcode("pass")
        self.assertFalse(self.pip_log.exists(), "pip ran through a symlinked venv")

    def test_symlinked_venv_missing_dev_tools_fails_without_pip(self) -> None:
        target = self._venv_with_fake_pip("elsewhere")
        (self.root / ".venv").symlink_to(target)
        proc = self._deadcode("raise SystemExit(1)")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("symlink", proc.stderr)
        self.assertIn("make dev-venv", proc.stderr)
        self.assertFalse(self.pip_log.exists(), "pip ran through a symlinked venv")

    def test_real_venv_missing_dev_tools_installs(self) -> None:
        self._venv_with_fake_pip()
        self._deadcode("raise SystemExit(1)")
        self.assertTrue(self.pip_log.exists(), "pip was not called")
        self.assertIn("-e .[dev]", self.pip_log.read_text())


if __name__ == "__main__":
    unittest.main()
