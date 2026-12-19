import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from core.cli_errors import CLIError, ExitCode
from tests.fixtures import bin_path, repo_root, run
from wifi import cli


class WifiCLITests(unittest.TestCase):
    def test_help_via_module_invocation(self):
        proc = run([sys.executable, "-m", "wifi", "--help"])
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Wi-Fi + network diagnostic helper", proc.stdout)

    def test_help_via_executable_script(self):
        root = repo_root()
        wrapper = bin_path("wifi")
        self.assertTrue(wrapper.exists(), "bin/wifi not found")
        proc = run([sys.executable, str(wrapper), "--help"], cwd=str(root))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Wi-Fi + network diagnostic helper", proc.stdout)

    def test_help_via_legacy_script(self):
        root = repo_root()
        wrapper = bin_path("wifi-assistant")
        self.assertTrue(wrapper.exists(), "bin/wifi-assistant not found")
        proc = run([sys.executable, str(wrapper), "--help"], cwd=str(root))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Wi-Fi + network diagnostic helper", proc.stdout)


class WifiMainDiagnoseFailureTests(unittest.TestCase):
    def _run_main(self, side_effect, extra=()):
        out, err = io.StringIO(), io.StringIO()
        with patch("wifi.cli.run_diagnosis", side_effect=side_effect):
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli.main(["diagnose", *extra])
        return rc, out.getvalue(), err.getvalue()

    def test_diagnose_failure_exits_error_with_message_on_stderr(self):
        rc, out, err = self._run_main(RuntimeError("probe exploded"))
        self.assertEqual(rc, int(ExitCode.ERROR))
        self.assertEqual(err, "Error: probe exploded\n")
        self.assertEqual(out, "")

    def test_diagnose_cli_error_preserves_its_exit_code(self):
        rc, out, err = self._run_main(CLIError("bad target", code=ExitCode.USAGE))
        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertEqual(err, "Error: bad target\n")
        self.assertEqual(out, "")

    def test_diagnose_failure_does_not_write_out_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "diag.txt"
            rc, _, _ = self._run_main(RuntimeError("boom"), ["--out", str(out_path)])
            self.assertEqual(rc, int(ExitCode.ERROR))
            self.assertFalse(out_path.exists())


if __name__ == "__main__":
    unittest.main()
