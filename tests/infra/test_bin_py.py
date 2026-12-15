"""``bin/py`` must run its own checkout's code, whatever PYTHONPATH says.

``bin/py`` replaces hand-typed ``PYTHONPATH="$PWD/src" python3 ...`` in docs and
workflows (worktree-isolated Claude Code sessions refuse a ``PYTHONPATH=``
prefix). Its contract mirrors the Makefile's ``RUNPY``: run ``<root>/.venv``'s
interpreter with ``PYTHONPATH`` *replaced* by ``<root>/src``.

Each test copies the real script into a throwaway root whose ``.venv/bin/python``
links to the test interpreter, so the suite needs no real venv (CI has none) and
the copy is byte-identical to what ships.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs this repo's own bin/py under a fixed interpreter
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_PY = REPO_ROOT / "bin" / "py"


def _make_root(base: Path, *, with_venv: bool = True) -> Path:
    """A minimal checkout: bin/py, src/probe_pkg (ORIGIN='ours'), optional venv."""
    root = base / "root"
    (root / "bin").mkdir(parents=True)
    shutil.copy2(BIN_PY, root / "bin" / "py")
    pkg = root / "src" / "probe_pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text('ORIGIN = "ours"\n')
    if with_venv:
        (root / ".venv" / "bin").mkdir(parents=True)
        (root / ".venv" / "bin" / "python").symlink_to(sys.executable)
    return root


def _make_decoy(base: Path, marker: Path) -> Path:
    """A foreign PYTHONPATH entry: a shadowing probe_pkg plus a sitecustomize."""
    decoy = base / "decoy"
    (decoy / "probe_pkg").mkdir(parents=True)
    (decoy / "probe_pkg" / "__init__.py").write_text('ORIGIN = "decoy"\n')
    (decoy / "sitecustomize.py").write_text(f"open({str(marker)!r}, 'w').write('ran')\n")
    return decoy


def _run(root: Path, args: list[str], *, cwd: Path, pythonpath: str | None):
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    if pythonpath is not None:
        env["PYTHONPATH"] = pythonpath
    return subprocess.run(  # nosec B603 - fixed script path, no shell, no user input
        [str(root / "bin" / "py"), *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
        timeout=60,
    )


class TestBinPy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_foreign_pythonpath_is_replaced_not_prepended(self) -> None:
        root = _make_root(self.tmp)
        marker = self.tmp / "sitecustomize-ran"
        decoy = _make_decoy(self.tmp, marker)
        proc = _run(
            root,
            [
                "-c",
                "import os, probe_pkg; print(probe_pkg.ORIGIN); print(os.environ['PYTHONPATH'])",
            ],
            cwd=root,
            pythonpath=str(decoy),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        origin, pythonpath = proc.stdout.split()
        self.assertEqual(origin, "ours")
        self.assertEqual(pythonpath, str((root / "src").resolve()))
        self.assertFalse(marker.exists(), "foreign sitecustomize.py executed")

    def test_decoy_is_live_without_the_wrapper(self) -> None:
        # Control for the test above: the decoy really does shadow and run
        # when the same interpreter is started without bin/py's repair.
        marker = self.tmp / "sitecustomize-ran"
        decoy = _make_decoy(self.tmp, marker)
        env = {**os.environ, "PYTHONPATH": str(decoy)}
        proc = subprocess.run(  # nosec B603 - fixed interpreter, no shell
            [sys.executable, "-c", "import probe_pkg; print(probe_pkg.ORIGIN)"],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc.stdout.strip(), "decoy")
        self.assertTrue(marker.exists())

    def test_resolves_root_from_script_location_not_cwd(self) -> None:
        root = _make_root(self.tmp)
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        proc = _run(
            root,
            ["-c", "import probe_pkg; print(probe_pkg.ORIGIN)"],
            cwd=elsewhere,
            pythonpath=None,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ours")

    def test_forwards_arguments_and_exit_code(self) -> None:
        root = _make_root(self.tmp)
        proc = _run(
            root,
            ["-c", "import sys; print(sys.argv[1:]); sys.exit(3)", "a", "b c"],
            cwd=root,
            pythonpath=None,
        )
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(proc.stdout.strip(), "['a', 'b c']")

    def test_missing_venv_fails_loudly(self) -> None:
        root = _make_root(self.tmp, with_venv=False)
        proc = _run(root, ["-c", "print('ran')"], cwd=root, pythonpath=None)
        self.assertEqual(proc.returncode, 127)
        self.assertNotIn("ran", proc.stdout)
        self.assertIn("make venv", proc.stderr)


if __name__ == "__main__":
    unittest.main()
