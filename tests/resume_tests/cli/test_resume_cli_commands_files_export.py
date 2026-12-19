"""Command execution resume CLI tests: files tidy, experience export, PDF export, direct-command sad paths."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import unittest

from core.cli_errors import CLIError, ExitCode
from tests.fixtures import TempDirMixin, run, temp_yaml_file


class TestResumeCLIFilesTidy(unittest.TestCase):
    """Test resume files tidy command functionality."""

    def test_files_tidy_archive(self):
        """Test files tidy archives old files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create test files with different timestamps
            for i in range(4):
                path = os.path.join(tmpdir, f"test_{i}.json")
                with open(path, "w") as f:
                    f.write("{}")
                # Modify mtime to simulate age
                import time

                os.utime(path, (time.time() - i * 86400, time.time() - i * 86400))

            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "files",
                    "tidy",
                    "--dir",
                    tmpdir,
                    "--suffixes",
                    ".json",
                    "--keep",
                    "2",
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_files_tidy_delete(self):
        """Test files tidy with --delete flag."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create test files
            for i in range(4):
                path = os.path.join(tmpdir, f"test_{i}.json")
                with open(path, "w") as f:
                    f.write("{}")
                import time

                os.utime(path, (time.time() - i * 86400, time.time() - i * 86400))

            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "files",
                    "tidy",
                    "--dir",
                    tmpdir,
                    "--suffixes",
                    ".json",
                    "--keep",
                    "2",
                    "--delete",
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_files_tidy_purge_temp(self):
        """Test files tidy with --purge-temp flag."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a temp file
            temp_path = os.path.join(tmpdir, "~$test.docx")
            with open(temp_path, "w") as f:
                f.write("temp")

            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "files",
                    "tidy",
                    "--dir",
                    tmpdir,
                    "--purge-temp",
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            # Temp file should be removed
            self.assertFalse(os.path.exists(temp_path))


class TestResumeCLIExperienceExport(unittest.TestCase):
    """Test resume experience export command functionality."""

    def test_experience_export_from_data(self):
        """Test experience export from data file."""
        data = {
            "name": "Test User",
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme Corp",
                    "start": "2020",
                    "end": "Present",
                    "bullets": ["Built systems", "Led team", "Optimized performance"],
                }
            ],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "experience.yaml")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "experience",
                        "export",
                        "--data",
                        data_path,
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertTrue(os.path.exists(out_path))

    def test_experience_export_with_max_bullets(self):
        """Test experience export with --max-bullets."""
        data = {
            "name": "Test User",
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme",
                    "bullets": ["One", "Two", "Three", "Four", "Five"],
                }
            ],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "experience.yaml")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "experience",
                        "export",
                        "--data",
                        data_path,
                        "--max-bullets",
                        "2",
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_experience_export_missing_args(self):
        """Test experience export with no --data or --resume raises error."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "experience.yaml")
            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "experience",
                    "export",
                    "--out",
                    out_path,
                ]
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("--data", proc.stderr.lower() + proc.stdout.lower())


class TestResumeCLIExportPdf(unittest.TestCase):
    """Test resume export-pdf subcommand.

    BLOCKER 4 strategy: Option A (subprocess-based) for all tests.
    All tests drive the CLI as a subprocess (matching the rest of this file).
    The soffice-absent sad path is made hermetic by passing a PATH that
    excludes soffice, which causes convert_docx_to_pdf's FileNotFoundError
    branch to fire deterministically — no parent-process mocking needed.
    """

    # --------------------------------------------------------------------------
    # Helpers
    # --------------------------------------------------------------------------

    @staticmethod
    def _run_export_pdf(args: list[str], *, env: dict | None = None):
        """Run `resume export-pdf <args>` as a subprocess.

        When *env* is None, the inherited environment is used.  Pass a dict to
        override the entire environment (e.g. to scrub PATH of soffice).
        """
        import subprocess  # nosec B404

        cmd = [sys.executable, "-m", "resume", "export-pdf"] + args
        return subprocess.run(  # nosec B603
            cmd,
            capture_output=True,
            text=True,
            env=env,
        )

    # --------------------------------------------------------------------------
    # Happy path
    # --------------------------------------------------------------------------

    def test_export_pdf_happy_path_output_file_exists(self):
        """Happy path: conversion succeeds and the output PDF exists at the resolved path.

        Uses a real (but minimal) .docx created by python-docx so the file is
        valid.  Requires soffice on PATH; skipped when absent.
        """
        import shutil

        if not shutil.which("soffice"):
            self.skipTest("soffice not installed — happy-path test skipped")
        try:
            from docx import Document  # noqa: F401
        except Exception:
            self.skipTest("python-docx not installed")

        from docx import Document

        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = os.path.join(tmpdir, "myresume.docx")
            out_path = os.path.join(tmpdir, "myresume.pdf")
            Document().save(docx_path)

            proc = self._run_export_pdf(
                [
                    "--docx",
                    docx_path,
                    "--out",
                    out_path,
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(os.path.exists(out_path), msg=f"PDF not found; stderr={proc.stderr}")

    # --------------------------------------------------------------------------
    # Sad path: soffice absent / conversion failure
    # --------------------------------------------------------------------------

    def test_export_pdf_soffice_absent_exits_error_with_libreoffice_message(self):
        """Sad path: soffice absent on PATH → exit ERROR (1) and stderr names LibreOffice.

        BLOCKER 4 (Option A): pass PATH=/nonexistent so subprocess cannot find soffice.
        BLOCKER 5: asserts BOTH returncode and stderr substring.
        BLOCKER 6: conversion failure exits ERROR (1), not USAGE (2).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a minimal but real-looking .docx so the CLI gets past the
            # file-existence check and actually attempts conversion.
            docx_path = os.path.join(tmpdir, "resume.docx")
            try:
                from docx import Document

                Document().save(docx_path)
            except Exception:
                # Fallback: write a stub file that passes the existence check.
                with open(docx_path, "wb") as f:
                    f.write(b"PK\x03\x04")  # PKZIP magic — not a valid docx but the file exists

            out_path = os.path.join(tmpdir, "resume.pdf")
            # Scrub PATH so soffice cannot be found — this makes convert_docx_to_pdf
            # raise FileNotFoundError, which is returned as False → CLIError exit 1.
            empty_path_env = dict(os.environ, PATH="/nonexistent")

            proc = self._run_export_pdf(
                [
                    "--docx",
                    docx_path,
                    "--out",
                    out_path,
                ],
                env=empty_path_env,
            )

            # BLOCKER 6: conversion failure is ERROR (1)
            self.assertEqual(proc.returncode, 1, msg=f"expected exit 1; stderr={proc.stderr}")
            # BLOCKER 5: stderr must mention LibreOffice (the remedy named in the error message)
            self.assertIn(
                "LibreOffice",
                proc.stderr,
                msg=f"expected 'LibreOffice' in stderr; got: {proc.stderr!r}",
            )

    # --------------------------------------------------------------------------
    # Sad path: missing --docx file
    # --------------------------------------------------------------------------

    def test_export_pdf_missing_docx_exits_usage_with_not_found_message(self):
        """Sad path: --docx file does not exist → exit USAGE (2) and stderr says not found.

        BLOCKER 5: asserts BOTH returncode and stderr substring.
        BLOCKER 6: missing input file must exit USAGE (2), not ERROR (1).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            absent_docx = os.path.join(tmpdir, "ghost.docx")
            out_path = os.path.join(tmpdir, "ghost.pdf")
            # absent_docx deliberately not created

            proc = self._run_export_pdf(
                [
                    "--docx",
                    absent_docx,
                    "--out",
                    out_path,
                ]
            )

            # BLOCKER 6: missing file → USAGE (2)
            self.assertEqual(proc.returncode, 2, msg=f"expected exit 2; stderr={proc.stderr}")
            # BLOCKER 5: stderr must say something about the file not being found
            self.assertIn(
                "not found",
                proc.stderr.lower(),
                msg=f"expected 'not found' in stderr; got: {proc.stderr!r}",
            )

    # --------------------------------------------------------------------------
    # Regression: distinct inputs must not collide on the same output path
    # --------------------------------------------------------------------------

    def test_export_pdf_different_inputs_resolve_to_different_output_paths(self):
        """Regression: two different --docx inputs must not resolve to the same output path.

        BLOCKER 3 follow-up: with kind=docx.stem, omitting --out uses the stem of the
        input file, so 'alpha.docx' → '<data-home>/.../alpha.pdf' and
        'beta.docx' → '<data-home>/.../beta.pdf'.  They must differ.
        This test verifies the _resolve_out behaviour without actually running soffice.
        """
        import argparse

        from resume.cli.helpers import _resolve_out

        with tempfile.TemporaryDirectory() as tmpdir:
            # Simulate args with no explicit --out and a custom --out-dir so
            # we don't write to the real data home.
            def make_args() -> argparse.Namespace:
                return argparse.Namespace(out=None, out_dir=tmpdir, profile=None)

            alpha_args = make_args()
            beta_args = make_args()

            # _resolve_out(args, suffix, kind=stem) is the post-BLOCKER-3 call
            alpha_path = _resolve_out(alpha_args, ".pdf", kind="alpha")
            beta_path = _resolve_out(beta_args, ".pdf", kind="beta")

            self.assertNotEqual(
                str(alpha_path),
                str(beta_path),
                msg=(
                    f"Two different inputs resolve to the same output path: {alpha_path!r}. "
                    "This is the silent-overwrite bug from BLOCKER 3."
                ),
            )


class TestResumeCLIDirectCommandSadPaths(TempDirMixin, unittest.TestCase):
    """Sad paths for command functions called directly (no subprocess)."""

    def _write(self, name: str, text: str) -> str:
        path = os.path.join(self.tmpdir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def _args(self, **kw):
        ns = argparse.Namespace(profile=None, out=None, out_dir=self.tmpdir)
        for k, v in kw.items():
            setattr(ns, k, v)
        return ns

    def _assert_not_dict_usage_error(self, call):
        with self.assertRaises(CLIError) as ctx:
            call()
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertIn("candidate data must be a dict", str(ctx.exception))
        self.assertIn("list", str(ctx.exception))

    def test_cmd_align_rejects_non_dict_data_file(self):
        from resume.cli.cmd_align import cmd_align

        data = self._write("data.yaml", "- one\n- two\n")
        job = self._write("job.yaml", "title: x\n")
        out = os.path.join(self.tmpdir, "al.json")
        args = self._args(data=data, job=job, tailored=None, out=out)
        self._assert_not_dict_usage_error(lambda: cmd_align(args))
        self.assertFalse(os.path.exists(out))

    def test_cmd_align_rejects_path_traversal_profile(self):
        from resume.cli.cmd_align import cmd_align

        data = self._write("data.yaml", "name: A\n")
        job = self._write("job.yaml", "title: x\n")
        args = self._args(data=data, job=job, tailored=None, profile="../evil")
        with self.assertRaises(CLIError) as ctx:
            cmd_align(args)
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)

    def test_cmd_summarize_rejects_non_dict_data_file(self):
        from resume.cli.cmd_summarize import cmd_summarize

        data = self._write("data.yaml", "- one\n- two\n")
        out = os.path.join(self.tmpdir, "sum.md")
        args = self._args(data=data, seed=None, out=out)
        self._assert_not_dict_usage_error(lambda: cmd_summarize(args))
        self.assertFalse(os.path.exists(out))

    def test_cmd_candidate_init_rejects_non_dict_data_file(self):
        from resume.cli.cmd_align import cmd_candidate_init

        data = self._write("data.yaml", "- one\n- two\n")
        out = os.path.join(self.tmpdir, "cand.yaml")
        args = self._args(data=data, include_experience=False, max_bullets=3, out=out)
        self._assert_not_dict_usage_error(lambda: cmd_candidate_init(args))
        self.assertFalse(os.path.exists(out))

    def test_cmd_candidate_init_rejects_path_traversal_profile(self):
        from resume.cli.cmd_align import cmd_candidate_init

        data = self._write("data.yaml", "name: A\n")
        args = self._args(data=data, include_experience=False, max_bullets=3, profile="a/b")
        with self.assertRaises(CLIError) as ctx:
            cmd_candidate_init(args)
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)

    def test_cmd_style_build_rejects_path_traversal_profile_even_with_out(self):
        from resume.cli.cmd_style import cmd_style_build

        out = os.path.join(self.tmpdir, "style.json")
        args = self._args(corpus_dir=self.tmpdir, profile="../evil", out=out)
        with self.assertRaises(CLIError) as ctx:
            cmd_style_build(args)
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertFalse(os.path.exists(out))

    def test_cmd_structure_without_python_docx_raises_runtime_error(self):
        from unittest import mock

        from resume.cli.cmd_render import cmd_structure

        out = os.path.join(self.tmpdir, "struct.json")
        args = self._args(source="ref.docx", out=out)
        with mock.patch("resume.structure.safe_import", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "requires python-docx"):
                cmd_structure(args)
        self.assertFalse(os.path.exists(out))

    def test_cmd_structure_rejects_path_traversal_profile(self):
        from unittest import mock

        from resume.cli.cmd_render import cmd_structure

        args = self._args(source="ref.docx", profile="../evil")
        with mock.patch("resume.cli.cmd_render.infer_structure_from_docx", return_value={}):
            with self.assertRaises(CLIError) as ctx:
                cmd_structure(args)
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
