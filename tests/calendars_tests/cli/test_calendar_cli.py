import sys
import unittest

from tests.fixtures import bin_path, has_pyyaml, repo_root, run


class CalendarCLITests(unittest.TestCase):
    def test_help_via_module_invocation(self):
        proc = run([sys.executable, "-m", "calendars", "--help"])
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Calendar Assistant CLI", proc.stdout)

    test_help_via_module_invocation = unittest.skipUnless(
        has_pyyaml(), "requires PyYAML to import CLI"
    )(test_help_via_module_invocation)

    def test_help_via_assistant_wrapper(self):
        root = repo_root()
        wrapper = bin_path("assistant")
        self.assertTrue(wrapper.exists(), "bin/assistant not found")
        proc = run([sys.executable, str(wrapper), "calendar", "--help"], cwd=str(root))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Calendar Assistant CLI", proc.stdout)

    test_help_via_assistant_wrapper = unittest.skipUnless(
        has_pyyaml(), "requires PyYAML to import CLI"
    )(test_help_via_assistant_wrapper)

    def test_help_via_calendar_wrapper(self):
        root = repo_root()
        wrapper = bin_path("calendar")
        self.assertTrue(wrapper.exists(), "bin/calendar not found")
        proc = run([sys.executable, str(wrapper), "--help"], cwd=str(root))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Calendar Assistant CLI", proc.stdout)

    test_help_via_calendar_wrapper = unittest.skipUnless(
        has_pyyaml(), "requires PyYAML to import CLI"
    )(test_help_via_calendar_wrapper)

    def test_help_via_legacy_wrapper(self):
        root = repo_root()
        wrapper = bin_path("calendar-assistant")
        self.assertTrue(wrapper.exists(), "bin/calendar-assistant not found")
        proc = run([sys.executable, str(wrapper), "--help"], cwd=str(root))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Calendar Assistant CLI", proc.stdout)

    test_help_via_legacy_wrapper = unittest.skipUnless(
        has_pyyaml(), "requires PyYAML to import CLI"
    )(test_help_via_legacy_wrapper)


@unittest.skipUnless(has_pyyaml(), "requires PyYAML to import CLI")
class CalendarMainSadPathTests(unittest.TestCase):
    """calendars.cli.main.main(): argparse rejections and handler errors map to exit codes."""

    ICS_DRAFT = ["outlook", "ics-draft", "--config", "plan.yaml", "--recipient", "a@b.com"]

    def _main(self, argv):
        import contextlib
        import io

        from calendars.cli.main import main

        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                rc = main(argv)
            except SystemExit as exc:  # NOSONAR - capturing the argparse exit code under test; re-raising would defeat the test  # fmt: skip
                return exc.code, err.getvalue()
        return rc, err.getvalue()

    def test_unknown_subcommand_exits_2_with_invalid_choice(self):
        code, msg = self._main(["bogus-subcommand"])
        self.assertEqual(code, 2)
        self.assertIn("invalid choice: 'bogus-subcommand'", msg)

    def test_missing_required_args_exits_2_and_names_them(self):
        code, msg = self._main(["outlook", "ics-draft"])
        self.assertEqual(code, 2)
        self.assertIn("the following arguments are required: --config", msg)

    def test_handler_success_returns_its_exit_code(self):
        from unittest import mock

        with mock.patch("calendars.cli.main.run_outlook_ics_draft", return_value=0) as m:
            code, _ = self._main(self.ICS_DRAFT)
        self.assertEqual(code, 0)
        self.assertEqual(m.call_count, 1)

    def test_handler_unexpected_exception_maps_to_nonzero_exit_and_stderr(self):
        from unittest import mock

        from core.cli_errors import ExitCode

        with mock.patch(
            "calendars.cli.main.run_outlook_ics_draft", side_effect=RuntimeError("boom")
        ) as m:
            code, msg = self._main(self.ICS_DRAFT)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(code, ExitCode.ERROR)
        self.assertIn("Error: boom", msg)

    def test_handler_cli_error_returns_its_declared_code(self):
        from unittest import mock

        from core.cli_errors import ExitCode, NotFoundError

        with mock.patch(
            "calendars.cli.main.run_outlook_ics_draft",
            side_effect=NotFoundError("plan missing", hint="check path"),
        ):
            code, msg = self._main(self.ICS_DRAFT)
        self.assertEqual(code, ExitCode.NOT_FOUND)
        self.assertIn("Error: plan missing", msg)
        self.assertIn("Hint: check path", msg)
