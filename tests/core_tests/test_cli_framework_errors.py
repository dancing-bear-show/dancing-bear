"""Tests for CLI framework components: exit codes, CLIError and handle_error."""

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
    handle_error,
)


class TestExitCodes(unittest.TestCase):
    """Test exit code definitions."""

    def test_exit_codes_are_integers(self):
        self.assertEqual(ExitCode.SUCCESS, 0)
        self.assertEqual(ExitCode.ERROR, 1)
        self.assertEqual(ExitCode.USAGE, 2)
        self.assertEqual(ExitCode.INTERRUPTED, 130)

    def test_error_types_have_correct_codes(self):
        self.assertEqual(ConfigError("test").code, ExitCode.CONFIG_ERROR)
        self.assertEqual(AuthError("test").code, ExitCode.AUTH_ERROR)
        self.assertEqual(NetworkError("test").code, ExitCode.NETWORK_ERROR)
        self.assertEqual(NotFoundError("test").code, ExitCode.NOT_FOUND)
        self.assertEqual(UsageError("test").code, ExitCode.USAGE)


class TestCLIError(unittest.TestCase):
    """Test CLIError class."""

    def test_error_message(self):
        err = CLIError("Something went wrong")
        self.assertEqual(str(err), "Something went wrong")

    def test_error_with_hint(self):
        err = CLIError("Failed", hint="Try again")
        self.assertEqual(err.message, "Failed")
        self.assertEqual(err.hint, "Try again")

    def test_error_default_code(self):
        err = CLIError("Error")
        self.assertEqual(err.code, ExitCode.ERROR)


class TestHandleError(unittest.TestCase):
    """Test error handling."""

    def test_handle_cli_error(self):
        err = CLIError("Test error", ExitCode.CONFIG_ERROR)
        with patch("sys.stderr", new_callable=io.StringIO) as mock_stderr:
            code = handle_error(err)
            self.assertEqual(code, ExitCode.CONFIG_ERROR)
            self.assertIn("Test error", mock_stderr.getvalue())

    def test_handle_cli_error_with_hint(self):
        err = CLIError("Test error", hint="Check config")
        with patch("sys.stderr", new_callable=io.StringIO) as mock_stderr:
            handle_error(err)
            output = mock_stderr.getvalue()
            self.assertIn("Test error", output)
            self.assertIn("Check config", output)

    def test_handle_keyboard_interrupt(self):
        with patch("sys.stderr", new_callable=io.StringIO):
            code = handle_error(KeyboardInterrupt())
            self.assertEqual(code, ExitCode.INTERRUPTED)

    def test_handle_unexpected_error(self):
        with patch("sys.stderr", new_callable=io.StringIO) as mock_stderr:
            code = handle_error(ValueError("Unexpected"))
            self.assertEqual(code, ExitCode.ERROR)
            self.assertIn("Unexpected", mock_stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
