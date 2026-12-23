"""Tests for CLI framework components: CLIApp, argv normalisation and the helpful parser."""

from __future__ import annotations

import io
import unittest
from unittest.mock import patch

from core.cli_errors import (
    AuthError,
    CLIError,
    ConfigError,
    ExitCode,
    NetworkError,
    NotFoundError,
    UsageError,
)
from core.cli_framework import CLIApp
from core.cli_framework_group import quick_cli
from core.cli_framework_parser import _HelpfulArgumentParser


class TestCLIApp(unittest.TestCase):
    """Test CLI application framework."""

    def test_create_app(self):
        app = CLIApp("test-app", "A test application")
        self.assertEqual(app.name, "test-app")
        self.assertEqual(app.description, "A test application")

    def test_register_command(self):
        app = CLIApp("test", "Test")

        @app.command("greet", help="Say hello")
        def cmd_greet(args):
            return 0

        self.assertIn("greet", app._commands)
        self.assertEqual(app._commands["greet"].help, "Say hello")

    def test_register_command_with_argument(self):
        app = CLIApp("test", "Test")

        @app.command("greet", help="Say hello")
        @app.argument("--name", "-n", help="Name to greet")
        def cmd_greet(args):
            return 0

        cmd_def = app._commands["greet"]
        self.assertEqual(len(cmd_def.arguments), 1)
        self.assertEqual(cmd_def.arguments[0].name_or_flags, ("--name", "-n"))

    def test_run_command(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("echo", help="Echo a message")
        @app.argument("message", help="Message to echo")
        def cmd_echo(args):
            return 0

        result = app.run(["echo", "hello"])
        self.assertEqual(result, ExitCode.SUCCESS)

    def test_run_without_command(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("foo", help="Foo command")
        def cmd_foo(args):
            return 0

        with patch("sys.stdout", new_callable=io.StringIO):
            result = app.run([])
            self.assertEqual(result, ExitCode.USAGE)

    def test_command_with_parent(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("outlook.add", help="Add outlook item")
        def cmd_outlook_add(args):
            return 0

        self.assertIn("outlook.add", app._commands)
        cmd_def = app._commands["outlook.add"]
        self.assertEqual(cmd_def.name, "add")
        self.assertEqual(cmd_def.parent, "outlook")

    def test_command_group(self):
        app = CLIApp("test", "Test", add_common_args=False)
        outlook = app.group("outlook", help="Outlook commands")

        @outlook.command("add", help="Add item")
        def cmd_add(args):
            return 42

        @outlook.command("list", help="List items")
        def cmd_list(args):
            return 0

        self.assertIn("outlook.add", app._commands)
        self.assertIn("outlook.list", app._commands)

    def test_error_handling(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("fail", help="Always fails")
        def cmd_fail(args):
            raise CLIError("Intentional failure", ExitCode.CONFIG_ERROR)

        with patch("sys.stderr", new_callable=io.StringIO):
            result = app.run(["fail"])
            self.assertEqual(result, ExitCode.CONFIG_ERROR)

    def test_quick_cli(self):
        app = quick_cli("quick-test", "Quick test app")
        self.assertIsInstance(app, CLIApp)
        self.assertEqual(app.name, "quick-test")


class TestNormalizeArgv(unittest.TestCase):
    """Test CLIApp.normalize_argv() '--' separator handling."""

    def test_no_separator_unchanged(self):
        argv = ["search", "--contains", "test"]
        self.assertEqual(CLIApp.normalize_argv(argv), argv)

    def test_strips_first_bare_separator(self):
        argv = ["search", "--", "--contains", "test"]
        self.assertEqual(CLIApp.normalize_argv(argv), ["search", "--contains", "test"])

    def test_trailing_separator_preserved(self):
        argv = ["search", "--contains", "test", "--"]
        self.assertEqual(CLIApp.normalize_argv(argv), argv)

    def test_only_first_separator_stripped_second_preserved(self):
        # The first '--' is the optional subcommand/flag separator; a second
        # '--' still guards a positional value that looks like a flag.
        argv = ["cmd", "--", "--opt", "--", "--literal-value"]
        self.assertEqual(
            CLIApp.normalize_argv(argv),
            ["cmd", "--opt", "--", "--literal-value"],
        )

    def test_empty_argv(self):
        self.assertEqual(CLIApp.normalize_argv([]), [])

    def test_single_trailing_separator_preserved(self):
        # A lone '--' with nothing after it carries no separator information
        # here and is left untouched, same as any other trailing '--'.
        self.assertEqual(CLIApp.normalize_argv(["--"]), ["--"])


class TestHelpfulArgumentParser(unittest.TestCase):
    """Test _HelpfulArgumentParser's 'did you mean' suggestions on error."""

    def _make_parser(self):
        parser = _HelpfulArgumentParser(prog="test-app", add_help=False)
        parser.add_argument("--agentic-format", choices=["text", "yaml", "json"], default="text")
        sub = parser.add_subparsers(dest="command")
        sub.add_parser("search")
        sub.add_parser("send")
        return parser

    def _make_parser_with_global_flag(self):
        parser = _HelpfulArgumentParser(prog="test-app", add_help=False)
        parser.add_argument("--profile")
        parser.add_argument("--verbose", action="store_true")
        sub = parser.add_subparsers(dest="command")
        sub.add_parser("auth")
        return parser

    def _parse_and_capture_stderr(self, parser, argv: list[str]) -> str:
        """Run parser.parse_args(argv), which must SystemExit, and return stderr."""
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(SystemExit):
                parser.parse_args(argv)
        return stderr.getvalue()

    def test_misplaced_no_arg_flag_example_omits_value_placeholder(self):
        """A store_true flag takes no argument, so the example must not add one.

        "test-app --verbose <value> <command>" is itself an invalid invocation;
        a hint that suggests one is no better than the bug it replaced.
        """
        parser = self._make_parser_with_global_flag()
        output = self._parse_and_capture_stderr(parser, ["auth", "--verbose"])

        self.assertIn("test-app --verbose <command>", output)
        self.assertNotIn("--verbose <value>", output)

    def test_misplaced_global_flag_explains_position_not_spelling(self):
        """A real global flag used after the subcommand must not be echoed back.

        Regression: `mail auth --profile personal` produced "Unknown flag
        '--profile'. Did you mean: --profile?" — the suggester found the flag on
        the top-level parser and proposed the identical spelling, naming neither
        the cause (wrong position) nor the fix.
        """
        parser = self._make_parser_with_global_flag()
        output = self._parse_and_capture_stderr(parser, ["auth", "--profile", "personal"])

        self.assertIn("must come before the subcommand", output)
        self.assertNotIn("Did you mean: --profile", output)

    def test_genuinely_misspelled_flag_still_suggests_correction(self):
        """The position hint must not swallow real did-you-mean suggestions."""
        parser = self._make_parser_with_global_flag()
        output = self._parse_and_capture_stderr(parser, ["auth", "--porfile", "personal"])

        self.assertIn("Did you mean: --profile", output)
        self.assertNotIn("must come before the subcommand", output)

    def test_invalid_subcommand_suggests_closest_match(self):
        parser = self._make_parser()
        output = self._parse_and_capture_stderr(parser, ["serch"])
        self.assertIn("Did you mean: search", output)

    def test_invalid_subcommand_usage_not_duplicated(self):
        parser = self._make_parser()
        output = self._parse_and_capture_stderr(parser, ["serch"])
        self.assertEqual(output.count("usage:"), 1)

    def test_invalid_flag_choice_does_not_suggest_subcommands(self):
        # Regression: an invalid --agentic-format choice must not be compared
        # against subcommand names (they share the "invalid choice" message).
        parser = self._make_parser()
        output = self._parse_and_capture_stderr(parser, ["--agentic-format", "xml"])
        self.assertNotIn("Did you mean: search", output)
        self.assertNotIn("Did you mean: send", output)

    def test_unrecognized_flag_suggests_similar_flag(self):
        # A non-prefix typo (extra trailing 't') so argparse's own prefix
        # matching doesn't silently resolve it to --agentic-format first.
        parser = self._make_parser()
        output = self._parse_and_capture_stderr(parser, ["search", "--agentic-formatt", "json"])
        self.assertIn("Did you mean", output)
        self.assertIn("--agentic-format", output)


class TestCLIAppSadPaths(unittest.TestCase):
    """Failure modes reachable through CLIApp.run."""

    def _run(self, app, argv):
        """Run app, returning (exit_code, stderr_text)."""
        err = io.StringIO()
        with patch("sys.stderr", err), patch("sys.stdout", new_callable=io.StringIO):
            code = app.run(argv)
        return code, err.getvalue()

    def test_command_typed_errors_map_to_exit_codes_and_hint(self):
        cases = (
            (ConfigError, ExitCode.CONFIG_ERROR),
            (AuthError, ExitCode.AUTH_ERROR),
            (NetworkError, ExitCode.NETWORK_ERROR),
            (NotFoundError, ExitCode.NOT_FOUND),
            (UsageError, ExitCode.USAGE),
        )
        for exc_cls, expected in cases:
            with self.subTest(error=exc_cls.__name__):
                app = CLIApp("test", "Test", add_common_args=False)

                @app.command("boom", help="Raises")
                def cmd_boom(args, _cls=exc_cls):
                    raise _cls("bad thing", hint="try again")

                code, err = self._run(app, ["boom"])
                self.assertEqual(code, expected)
                self.assertIn("Error: bad thing", err)
                self.assertIn("Hint: try again", err)

    def test_command_unexpected_exception_returns_generic_error(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("boom", help="Raises")
        def cmd_boom(args):
            raise ValueError("unexpected")

        code, err = self._run(app, ["boom"])
        self.assertEqual(code, ExitCode.ERROR)
        self.assertIn("Error: unexpected", err)

    def test_command_keyboard_interrupt_returns_interrupted(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("boom", help="Interrupted")
        def cmd_boom(args):
            raise KeyboardInterrupt

        code, err = self._run(app, ["boom"])
        self.assertEqual(code, ExitCode.INTERRUPTED)
        self.assertIn("Interrupted.", err)

    def test_unknown_command_exits_with_usage_code(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("known", help="Known")
        def cmd_known(args):
            return 0

        with self.assertRaises(SystemExit) as ctx:
            self._run(app, ["nope"])
        self.assertEqual(ctx.exception.code, 2)

    def test_argument_missing_required_positional_exits_with_usage_code(self):
        app = CLIApp("test", "Test", add_common_args=False)

        @app.command("echo", help="Echo")
        @app.argument("message", help="Message")
        def cmd_echo(args):
            return 0

        with self.assertRaises(SystemExit) as ctx:
            self._run(app, ["echo"])
        self.assertEqual(ctx.exception.code, 2)

    def test_group_command_error_maps_to_exit_code(self):
        app = CLIApp("test", "Test", add_common_args=False)
        grp = app.group("outlook", help="Outlook")

        @grp.command("add", help="Add")
        def cmd_add(args):
            raise NotFoundError("no such item")

        code, err = self._run(app, ["outlook", "add"])
        self.assertEqual(code, ExitCode.NOT_FOUND)
        self.assertIn("Error: no such item", err)

    def test_group_unknown_subcommand_exits_with_usage_code(self):
        app = CLIApp("test", "Test", add_common_args=False)
        grp = app.group("outlook", help="Outlook")

        @grp.command("add", help="Add")
        def cmd_add(args):
            return 0

        with self.assertRaises(SystemExit) as ctx:
            self._run(app, ["outlook", "nope"])
        self.assertEqual(ctx.exception.code, 2)

    def test_quick_cli_invalid_output_choice_exits_with_usage_code(self):
        app = quick_cli("quick", "Quick")

        @app.command("noop", help="Noop")
        def cmd_noop(args):
            return 0

        with self.assertRaises(SystemExit) as ctx:
            self._run(app, ["--output", "xml", "noop"])
        self.assertEqual(ctx.exception.code, 2)


class TestCommandRegistrationEdges(unittest.TestCase):
    """Edge cases in how command() resolves names and consumes pending args."""

    def setUp(self):
        self.app = CLIApp("test", "Test", add_common_args=False)

    def test_explicit_parent_keeps_dotted_name_unsplit(self):
        @self.app.command("a.b", parent="grp")
        def cmd(args):
            return 0

        self.assertIn("grp.a.b", self.app._commands)
        self.assertNotIn("a.b", self.app._commands)
        self.assertEqual(self.app._commands["grp.a.b"].name, "a.b")
        self.assertEqual(self.app._commands["grp.a.b"].parent, "grp")

    def test_space_separated_name_splits_into_parent_and_name(self):
        @self.app.command("outlook add")
        def cmd(args):
            return 0

        cmd_def = self.app._commands["outlook.add"]
        self.assertEqual((cmd_def.parent, cmd_def.name), ("outlook", "add"))

    def test_multi_dot_name_splits_only_on_first_dot(self):
        @self.app.command("a.b.c")
        def cmd(args):
            return 0

        cmd_def = self.app._commands["a.b.c"]
        self.assertEqual((cmd_def.parent, cmd_def.name), ("a", "b.c"))

    def test_pending_arguments_consumed_by_command_not_inherited_by_next(self):
        @self.app.command("first")
        @self.app.argument("--x")
        def first(args):
            return 0

        @self.app.command("second")
        def second(args):
            return 0

        self.assertEqual(len(self.app._commands["first"].arguments), 1)
        self.assertEqual(self.app._commands["second"].arguments, [])
        self.assertEqual(self.app._pending_arguments, [])

    def test_group_command_consumes_pending_arguments(self):
        grp = self.app.group("g")

        @grp.command("one")
        @grp.argument("--y")
        def one(args):
            return 0

        @grp.command("two")
        def two(args):
            return 0

        self.assertEqual(len(self.app._commands["g.one"].arguments), 1)
        self.assertEqual(self.app._commands["g.two"].arguments, [])
        self.assertEqual(self.app._pending_arguments, [])


if __name__ == "__main__":
    unittest.main()
