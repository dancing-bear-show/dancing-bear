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
import time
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


def _run(
    root: Path,
    args: list[str],
    *,
    cwd: Path,
    pythonpath: str | None,
    extra_env: dict[str, str] | None = None,
):
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    if pythonpath is not None:
        env["PYTHONPATH"] = pythonpath
    env.update(extra_env or {})
    return subprocess.run(  # nosec B603 - fixed script path, no shell, no user input
        [str(root / "bin" / "py"), *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
        timeout=60,
    )


def _write_makefile(root: Path, recipe: str) -> None:
    """Give the temp root a Makefile whose ``venv`` target runs ``recipe`` (tab-indented)."""
    body = "\n".join(f"\t{line}" for line in recipe.strip().splitlines())
    (root / "Makefile").write_text(f"venv:\n{body}\n")


def _lock_present(root: Path) -> bool:
    """True if the bootstrap lock exists. lexists: the lock is a (dangling) symlink."""
    return os.path.lexists(root / ".venv.bootstrap.lock")


def _link_venv_recipe() -> str:
    """Recipe lines that build .venv/bin/python -> the test interpreter."""
    return f"mkdir -p .venv/bin\nln -s {sys.executable} .venv/bin/python"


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
        proc = _run(
            root,
            ["-c", "print('ran')"],
            cwd=root,
            pythonpath=None,
            extra_env={"BIN_PY_NO_BOOTSTRAP": "1"},
        )
        self.assertEqual(proc.returncode, 127)
        self.assertNotIn("ran", proc.stdout)
        self.assertIn("make venv", proc.stderr)

    def test_missing_venv_without_makefile_fails_loudly(self) -> None:
        root = _make_root(self.tmp, with_venv=False)
        proc = _run(root, ["-c", "print('ran')"], cwd=root, pythonpath=None)
        self.assertEqual(proc.returncode, 127)
        self.assertNotIn("ran", proc.stdout)
        self.assertIn("make venv", proc.stderr)


@unittest.skipUnless(shutil.which("make"), "make not installed")
class TestBinPyBootstrap(unittest.TestCase):
    PROBE = ["-c", "import probe_pkg; print(probe_pkg.ORIGIN)"]

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = _make_root(self.tmp, with_venv=False)

    def test_builds_venv_and_keeps_stdout_clean(self) -> None:
        _write_makefile(self.root, "echo make-noise\n" + _link_venv_recipe())
        proc = _run(self.root, self.PROBE, cwd=self.root, pythonpath=None)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "ours\n")
        self.assertIn("'make venv'", proc.stderr)
        self.assertIn("make-noise", proc.stderr)
        self.assertFalse(_lock_present(self.root))

    def test_failed_bootstrap_exits_127_without_running_command(self) -> None:
        _write_makefile(self.root, "exit 1")
        proc = _run(self.root, ["-c", "print('ran')"], cwd=self.root, pythonpath=None)
        self.assertEqual(proc.returncode, 127)
        self.assertNotIn("ran", proc.stdout)
        self.assertIn("make venv", proc.stderr)
        self.assertFalse(_lock_present(self.root))

    def test_opt_out_does_not_run_make(self) -> None:
        marker = self.tmp / "make-ran"
        _write_makefile(self.root, f"touch {marker}\n" + _link_venv_recipe())
        proc = _run(
            self.root,
            self.PROBE,
            cwd=self.root,
            pythonpath=None,
            extra_env={"BIN_PY_NO_BOOTSTRAP": "1"},
        )
        self.assertEqual(proc.returncode, 127)
        self.assertIn("make venv", proc.stderr)
        self.assertFalse(marker.exists(), "make venv ran despite BIN_PY_NO_BOOTSTRAP=1")

    def test_concurrent_callers_bootstrap_once(self) -> None:
        counter = self.tmp / "counter"
        _write_makefile(
            self.root,
            f"sleep 1\necho built >> {counter}\n" + _link_venv_recipe(),
        )
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["BIN_PY_DEBUG"] = "1"  # set -x trace in stderr, so a CI flake is diagnosable
        procs = [
            subprocess.Popen(  # nosec B603 - fixed script path, no shell, no user input
                [str(self.root / "bin" / "py"), *self.PROBE],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(self.root),
                env=env,
            )
            for _ in range(2)
        ]
        results = [p.communicate(timeout=60) + (p.returncode,) for p in procs]
        diag = "\n".join(f"--- caller {i} rc={rc}\n{err}" for i, (_, err, rc) in enumerate(results))
        built = counter.read_text().splitlines() if counter.exists() else []
        self.assertEqual(built, ["built"], diag)
        for out, _, rc in results:
            self.assertEqual(rc, 0, diag)
            self.assertEqual(out, "ours\n", diag)
        self.assertFalse(_lock_present(self.root))

    def test_caller_waits_while_python_exists_but_build_is_unfinished(self) -> None:
        # `make venv` creates .venv/bin/python first and installs deps later.
        # A caller arriving in that window must wait, not exec a half-built venv.
        ready = self.root / "src" / "probe_pkg" / "ready.py"
        _write_makefile(self.root, f"{_link_venv_recipe()}\nsleep 2\ntouch {ready}")
        probe_ready = [
            "-c",
            f"import os; assert os.path.exists({str(ready)!r}), 'half-built venv'; print('ready')",
        ]
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        def start(args: list[str]) -> subprocess.Popen[str]:
            return subprocess.Popen(  # nosec B603 - fixed script path, no shell, no user input
                [str(self.root / "bin" / "py"), *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(self.root),
                env=env,
            )

        first = start(self.PROBE)
        deadline = time.monotonic() + 30
        while not (self.root / ".venv" / "bin" / "python").exists():
            self.assertLess(time.monotonic(), deadline, "bootstrap never created python")
            time.sleep(0.05)
        self.assertFalse(ready.exists(), "build finished too early; test proves nothing")
        second = start(probe_ready)
        out_a, err_a = first.communicate(timeout=60)
        out_b, err_b = second.communicate(timeout=60)
        self.assertEqual(first.returncode, 0, err_a)
        self.assertEqual(second.returncode, 0, err_b)
        self.assertEqual(out_a, "ours\n")
        self.assertEqual(out_b, "ready\n")

    def _reaped_pid(self) -> int:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])  # nosec B603 - fixed interpreter
        dead.wait()
        return dead.pid

    def _lock(self) -> Path:
        return self.root / ".venv.bootstrap.lock"

    def test_stale_lock_from_dead_holder_is_reclaimed(self) -> None:
        self._lock().symlink_to(str(self._reaped_pid()))
        _write_makefile(self.root, _link_venv_recipe())
        proc = _run(self.root, self.PROBE, cwd=self.root, pythonpath=None)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "ours\n")
        self.assertFalse(_lock_present(self.root))
        self.assertEqual(list(self.root.glob(".venv.bootstrap.lock.stale.*")), [])

    def test_live_lock_times_out_with_127(self) -> None:
        self._lock().symlink_to(str(os.getpid()))
        _write_makefile(self.root, _link_venv_recipe())
        proc = _run(
            self.root,
            self.PROBE,
            cwd=self.root,
            pythonpath=None,
            extra_env={"BIN_PY_BOOTSTRAP_TIMEOUT": "1"},
        )
        self.assertEqual(proc.returncode, 127)
        self.assertIn("timed out", proc.stderr)
        self.assertIn("rm -rf", proc.stderr)
        self.assertIn("make venv", proc.stderr)
        self.assertTrue(_lock_present(self.root), "a live holder's lock must be left alone")

    def test_live_lock_with_python_present_times_out_without_running(self) -> None:
        # Python exists but another caller holds the lock (build unfinished):
        # a timed-out waiter must refuse, not exec a possibly half-built venv.
        (self.root / ".venv" / "bin").mkdir(parents=True)
        (self.root / ".venv" / "bin" / "python").symlink_to(sys.executable)
        self._lock().symlink_to(str(os.getpid()))
        _write_makefile(self.root, "exit 1")
        proc = _run(
            self.root,
            ["-c", "print('ran')"],
            cwd=self.root,
            pythonpath=None,
            extra_env={"BIN_PY_BOOTSTRAP_TIMEOUT": "1"},
        )
        self.assertEqual(proc.returncode, 127, proc.stderr)
        self.assertNotIn("ran", proc.stdout)
        self.assertIn("make venv", proc.stderr)
        self.assertTrue(_lock_present(self.root))

    def test_opt_out_ignores_lock_and_execs_existing_python(self) -> None:
        (self.root / ".venv" / "bin").mkdir(parents=True)
        (self.root / ".venv" / "bin" / "python").symlink_to(sys.executable)
        self._lock().symlink_to(str(os.getpid()))
        proc = _run(
            self.root,
            self.PROBE,
            cwd=self.root,
            pythonpath=None,
            extra_env={"BIN_PY_NO_BOOTSTRAP": "1"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "ours\n")

    def test_lock_always_carries_the_holders_pid(self) -> None:
        # The lock is a symlink to the holder's PID, created atomically, so a
        # killed holder can never leave a pid-less lock that stalls everyone.
        seen = self.tmp / "seen"
        _write_makefile(
            self.root,
            f"readlink .venv.bootstrap.lock > {seen}\n" + _link_venv_recipe(),
        )
        proc = _run(self.root, self.PROBE, cwd=self.root, pythonpath=None)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(seen.read_text().strip().isdigit(), seen.read_text())

    def test_legacy_pidless_lock_dir_times_out_with_recovery_hint(self) -> None:
        self._lock().mkdir()
        _write_makefile(self.root, _link_venv_recipe())
        proc = _run(
            self.root,
            self.PROBE,
            cwd=self.root,
            pythonpath=None,
            extra_env={"BIN_PY_BOOTSTRAP_TIMEOUT": "1"},
        )
        self.assertEqual(proc.returncode, 127)
        self.assertIn("rm -rf", proc.stderr)


if __name__ == "__main__":
    unittest.main()
