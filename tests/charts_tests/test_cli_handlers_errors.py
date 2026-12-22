"""Tests for charts/cli.py CLIError raise sites and main()'s error boundary.

Covers:
  - C5 CLIError raise sites: _require_matplotlib, _read_text
  - main()'s CLIError boundary: sys.exit(handle_error(e)) wiring
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# C5 — CLIError raise sites
# ---------------------------------------------------------------------------


class TestRequireMatplotlibCLIError(unittest.TestCase):
    def test_import_error_raises_clierror(self):
        """_require_matplotlib raises CLIError (not SystemExit) when matplotlib absent."""
        from charts.cli import _require_matplotlib
        from core.cli_errors import CLIError, ExitCode

        with patch.dict(sys.modules, {"matplotlib": None}):
            with self.assertRaises(CLIError) as ctx:
                _require_matplotlib()
        self.assertEqual(ctx.exception.code, ExitCode.ERROR)
        self.assertIn("matplotlib", str(ctx.exception))

    def test_happy_path_no_raise(self):
        """_require_matplotlib succeeds when matplotlib is importable."""
        from charts.cli import _require_matplotlib

        mock_mpl = MagicMock()
        with patch.dict(sys.modules, {"matplotlib": mock_mpl}):
            # Should not raise
            _require_matplotlib()


class TestReadTextCLIError(unittest.TestCase):
    def test_missing_file_raises_clierror(self):
        """_read_text raises CLIError (not SystemExit) on OSError."""
        from charts.cli import _read_text
        from core.cli_errors import CLIError, ExitCode

        with self.assertRaises(CLIError) as ctx:
            _read_text("/nonexistent/path/to/file.json")
        self.assertEqual(ctx.exception.code, ExitCode.ERROR)

    def test_happy_path_reads_file(self):
        """_read_text returns file contents for a real file."""
        from charts.cli import _read_text

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            f.write('{"key": "val"}')
            fpath = f.name
        try:
            result = _read_text(fpath)
            self.assertEqual(result, '{"key": "val"}')
        finally:
            Path(fpath).unlink(missing_ok=True)

    def test_stdin_returns_content(self):
        """_read_text with '-' reads from stdin."""
        from charts.cli import _read_text

        fake_stdin = io.StringIO('{"stdin": true}')
        with patch("sys.stdin", fake_stdin):
            result = _read_text("-")
        self.assertEqual(result, '{"stdin": true}')


# ---------------------------------------------------------------------------
# main() CLIError boundary: sys.exit(handle_error(e))
# ---------------------------------------------------------------------------


class TestMainCLIErrorBoundary(unittest.TestCase):
    def test_clierror_from_require_matplotlib_causes_sys_exit(self):
        """main() catches CLIError raised by _require_matplotlib and calls sys.exit."""
        from charts.cli import main
        from core.cli_errors import CLIError, ExitCode

        def raise_clierror(*args, **kwargs):
            raise CLIError(
                "matplotlib is not installed. Run: pip install matplotlib", ExitCode.ERROR
            )

        with (
            patch("charts.cli._require_matplotlib", side_effect=raise_clierror),
            self.assertRaises(SystemExit) as ctx,
        ):
            main(["render", "--input", "f.json", "--output", "out.png"])
        self.assertEqual(ctx.exception.code, ExitCode.ERROR)

    def test_clierror_from_read_text_causes_sys_exit(self):
        """main() catches CLIError from _read_text and calls sys.exit."""
        from charts.cli import main
        from core.cli_errors import CLIError, ExitCode

        def raise_clierror(*args, **kwargs):
            raise CLIError("error: [Errno 2] No such file", ExitCode.ERROR)

        with (
            patch("charts.cli._require_matplotlib"),
            patch("charts.cli._read_text", side_effect=raise_clierror),
            self.assertRaises(SystemExit) as ctx,
        ):
            main(["render", "--input", "f.json", "--output", "out.png"])
        self.assertEqual(ctx.exception.code, ExitCode.ERROR)


if __name__ == "__main__":
    unittest.main()
