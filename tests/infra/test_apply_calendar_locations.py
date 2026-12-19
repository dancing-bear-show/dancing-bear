"""Tests for bin/apply-calendar-locations.

The script is copied into a temp tree next to a stub ``bin/calendar`` that logs
its argv, so no real calendar CLI runs.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs this repo's own shell script, no user input
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "bin" / "apply-calendar-locations"

_STUB_CALENDAR = """\
#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${CAL_LOG}"
"""


class TestApplyCalendarLocations(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        bindir = root / "bin"
        bindir.mkdir()
        self.script = bindir / "apply-calendar-locations"
        shutil.copy(SCRIPT, self.script)
        cal = bindir / "calendar"
        cal.write_text(_STUB_CALENDAR)
        for p in (self.script, cal):
            p.chmod(0o755)
        self.root = root
        self.log = root / "cal.log"
        self.plan = root / "a.plan.yaml"
        self.plan.write_text("x: 1\n")

    def _run(self, *args: str, plans_list: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "CAL_LOG": str(self.log),
            "DANCING_BEAR_CALENDAR_LOCATION_PLANS": str(plans_list or self.root / "missing.txt"),
        }
        return subprocess.run(  # nosec B603 - fixed script path, test-controlled args
            [str(self.script), *args], env=env, capture_output=True, text=True, check=False
        )

    def test_positional_plan_with_flag_passthrough(self) -> None:
        res = self._run("--dry-run", str(self.plan))
        self.assertEqual(res.returncode, 0, res.stderr)
        logged = self.log.read_text()
        self.assertIn(
            f"--profile outlook_personal outlook apply-locations --config {self.plan}", logged
        )
        self.assertTrue(logged.strip().endswith("--all-occurrences --dry-run"))

    def test_no_args_and_no_list_is_usage_error(self) -> None:
        res = self._run()
        self.assertEqual(res.returncode, 2)
        self.assertIn("usage:", res.stderr)
        self.assertFalse(self.log.exists())

    def test_list_file_skips_comments_blanks_and_expands_tilde(self) -> None:
        (self.root / "home.plan.yaml").write_text("y: 2\n")
        lst = self.root / "plans.txt"
        lst.write_text(f"# comment\n\n{self.plan}\n~/home.plan.yaml\n")
        res = self._run(plans_list=lst)
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = self.log.read_text().strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn(str(self.root / "home.plan.yaml"), lines[1])

    def test_empty_list_is_usage_error(self) -> None:
        lst = self.root / "plans.txt"
        lst.write_text("# only a comment\n\n")
        self.assertEqual(self._run(plans_list=lst).returncode, 2)

    def test_missing_plan_is_skipped(self) -> None:
        res = self._run(str(self.root / "nope.yaml"), str(self.plan))
        self.assertEqual(res.returncode, 0)
        self.assertIn("Skip missing file", res.stderr)
        self.assertEqual(len(self.log.read_text().strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
