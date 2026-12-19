# Source Generated with Decompyle++
# File: test_cli.cpython-39.pyc (Python 3.9)

import sys
import unittest

from tests.fixtures import bin_path, has_pyyaml, repo_root, run


class CLITests(unittest.TestCase):
    def test_help_via_module_invocation(self):
        proc = run([sys.executable, "-m", "mail", "--help"])
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Mail Assistant CLI", proc.stdout)

    test_help_via_module_invocation = unittest.skipUnless(
        has_pyyaml(), "requires PyYAML to import CLI"
    )(test_help_via_module_invocation)

    def test_help_via_executable_script(self):
        root = repo_root()
        wrapper = bin_path("mail")
        self.assertTrue(wrapper.exists(), "bin/mail not found")
        proc = run([sys.executable, str(wrapper), "--help"], cwd=str(root))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Mail Assistant CLI", proc.stdout)

    test_help_via_executable_script = unittest.skipUnless(
        has_pyyaml(), "requires PyYAML to import CLI"
    )(test_help_via_executable_script)

    def test_outlook_calendar_help(self):
        root = repo_root()
        wrapper = bin_path("mail")
        self.assertTrue(wrapper.exists(), "bin/mail not found")
        # With CLIApp, outlook calendar commands use dot notation (e.g., calendar.add)
        proc = run(
            [sys.executable, str(wrapper), "outlook", "calendar.add", "--help"], cwd=str(root)
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        # Ensure calendar add options are present in help output
        self.assertIn("--subject", proc.stdout)

    test_outlook_calendar_help = unittest.skipUnless(has_pyyaml(), "requires PyYAML to import CLI")(
        test_outlook_calendar_help
    )

    def test_env_setup_help(self):
        root = repo_root()
        wrapper = bin_path("mail")
        self.assertTrue(wrapper.exists(), "bin/mail not found")
        proc = run([sys.executable, str(wrapper), "env", "setup", "--help"], cwd=str(root))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Virtualenv directory", proc.stdout)

    test_env_setup_help = unittest.skipUnless(has_pyyaml(), "requires PyYAML to import CLI")(
        test_env_setup_help
    )


@unittest.skipUnless(has_pyyaml(), "requires PyYAML to import CLI")
class MainInProcessSadPathTests(unittest.TestCase):
    """In-process ``mail.cli.main.main`` argparse rejections (exit 2)."""

    def _main_exit(self, argv):
        import contextlib
        import io

        from mail.cli.main import main

        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(argv)
        return ctx.exception.code, err.getvalue()

    def test_unknown_top_level_subcommand_exits_2(self):
        code, err = self._main_exit(["bogus"])
        self.assertEqual(code, 2)
        self.assertIn("invalid choice: 'bogus'", err)
        # Positive control: a real subcommand's --help is accepted (exit 0).
        code, _ = self._main_exit(["labels", "--help"])
        self.assertEqual(code, 0)

    def test_unknown_nested_subcommand_exits_2(self):
        code, err = self._main_exit(["labels", "bogus"])
        self.assertEqual(code, 2)
        self.assertIn("invalid choice: 'bogus'", err)
        code, _ = self._main_exit(["labels", "sync", "--help"])
        self.assertEqual(code, 0)

    def test_missing_required_argument_exits_2(self):
        code, err = self._main_exit(["labels", "sync"])
        self.assertEqual(code, 2)
        self.assertIn("the following arguments are required: --config", err)

    def test_unrecognized_flag_exits_2(self):
        code, err = self._main_exit(["--nosuchflag"])
        self.assertEqual(code, 2)
        self.assertIn("unrecognized arguments: --nosuchflag", err)
