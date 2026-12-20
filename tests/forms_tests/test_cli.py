"""cli.py: exit codes, --strict, formats, the exception boundary, import hygiene."""

from __future__ import annotations

import re
import subprocess
import sys
import unittest

from core.cli_errors import UsageError
from tests.cli_no_subcommand_contract import NoSubcommandContractMixin
from tests.cli_separator_contract import SeparatorContractMixin
from tests.forms_tests.fixtures_case import FormsCase, patch_used, run_forms, sentinel


def run_module(*argv: str, code: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run forms in a fresh interpreter (import side effects only show up there)."""
    cmd = [sys.executable] + (["-c", code] if code else ["-m", "forms", *argv])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)  # nosec B603 - fixed argv


class TestExitCodes(FormsCase):
    def test_zero_on_success(self):
        fx = self.fixture("flat")
        self.assertEqual(run_forms("preflight", str(fx.spec)).rc, 0)
        self.assertEqual(run_forms("validate", str(fx.fill), "--spec", str(fx.spec)).rc, 0)

    def test_one_on_findings_including_load_failures(self):
        fx = self.fixture("flat", member_name=None)
        self.assertEqual(run_forms("validate", str(fx.fill), "--spec", str(fx.spec)).rc, 1)
        fx.spec.write_text("form: [", encoding="utf-8")
        self.assertEqual(run_forms("preflight", str(fx.spec)).rc, 1)

    def test_two_on_usage_errors(self):
        fx = self.fixture("flat")
        self.assertEqual(
            run_forms("build", str(fx.fill), "--spec", str(fx.spec)).rc, 2
        )  # --out missing
        self.assertEqual(run_forms("validate", str(fx.fill), "--format", "yaml").rc, 2)
        self.assertEqual(run_forms("nonsense").rc, 2)
        aliased = run_forms("build", str(fx.fill), "--spec", str(fx.spec), "--out", str(fx.pdf))
        self.assertEqual(aliased.rc, 2)
        self.assertNotEqual(aliased.err.strip(), "")

    def test_three_on_internal_error_and_the_text_stays_generic(self):
        fx = self.fixture("flat")
        boom = sentinel(1)
        with patch_used(
            "forms.cli", "preflight", "forms.preflight", side_effect=RuntimeError(boom)
        ):
            result = run_forms("preflight", str(fx.spec), "--format", "json")
        self.assertEqual(result.rc, 3)
        self.assertEqual(result.codes(), ["E_INTERNAL"])
        self.assertIn("RuntimeError", result.out)
        self.assertNotIn(boom, result.out + result.err)
        self.assertNotIn("Traceback", result.err)

    def test_usage_error_raised_inside_a_command_is_not_wrapped_as_internal(self):
        fx = self.fixture("flat")
        with patch_used(
            "forms.cli",
            "preflight",
            "forms.preflight",
            side_effect=UsageError("bad flag combination"),
        ):
            result = run_forms("preflight", str(fx.spec), "--format", "json")
        self.assertEqual(result.rc, 2)
        self.assertNotIn("E_INTERNAL", result.out)


class TestStrict(FormsCase):
    def test_strict_promotes_warnings(self):
        fx = self.fixture("flat", membr_name="typo")
        argv = ("validate", str(fx.fill), "--spec", str(fx.spec))
        self.assertEqual(run_forms(*argv).rc, 0)
        self.assertEqual(run_forms(*argv, "--strict").rc, 1)

    def test_strict_exempts_the_xfa_warnings(self):
        fx = self.fixture("xfa")
        pre = run_forms("preflight", str(fx.spec), "--strict", "--format", "json")
        self.assertEqual(pre.rc, 0, pre.out)
        self.assertIn("W_XFA", pre.codes())
        built = run_forms(
            "build",
            str(fx.fill),
            "--spec",
            str(fx.spec),
            "--out",
            str(fx.out()),
            "--strict",
            "--format",
            "json",
        )
        self.assertEqual(built.rc, 0, built.out)
        self.assertIn("W_XFA_DROPPED", built.codes())

    def test_info_lines_never_change_the_exit_code(self):
        fx = self.fixture("flat")
        result = run_forms("preflight", str(fx.spec), "--strict", "--format", "json")
        self.assertIn("I_LABEL_MAP", result.codes())
        self.assertEqual(result.rc, 0)


class TestFormats(FormsCase):
    def test_text_lines_and_summary(self):
        fx = self.fixture("flat", member_name=None)
        result = run_forms("validate", str(fx.fill), "--spec", str(fx.spec))
        lines = result.out.splitlines()
        self.assertRegex(lines[0], r"^ERROR E_MISSING_REQUIRED member_name: .+")
        self.assertEqual(lines[-1], "forms validate: 1 error, 0 warn")

    def test_json_for_every_command(self):
        fx = self.fixture("flat")
        for argv in (
            ("preflight", str(fx.spec)),
            ("validate", str(fx.fill), "--spec", str(fx.spec)),
            ("build", str(fx.fill), "--spec", str(fx.spec), "--out", str(fx.out())),
        ):
            with self.subTest(command=argv[0]):
                data = run_forms(*argv, "--format", "json").json()
                self.assertEqual(data["command"], argv[0])
                self.assertEqual(
                    set(data),
                    {"command", "ok", "errors", "warnings", "infos", "checked", "findings"},
                )

    def test_load_failures_render_in_the_requested_format(self):
        fx = self.fixture("flat")
        fx.spec.write_text("form: [", encoding="utf-8")
        bad_spec = run_forms("preflight", str(fx.spec), "--format", "json")
        self.assertEqual((bad_spec.rc, bad_spec.codes()), (1, ["E_SPEC"]))
        fx.fill.write_text("form: [", encoding="utf-8")
        text = run_forms("validate", str(fx.fill), "--spec", str(fx.spec))
        self.assertRegex(text.out.splitlines()[0], r"^ERROR E_(SPEC|FILL) ")

    def test_yaml_is_only_an_inspect_format(self):
        fx = self.fixture("flat")
        self.assertEqual(run_forms("inspect", str(fx.pdf), "--format", "yaml").rc, 0)
        for argv in (
            ("preflight", str(fx.spec)),
            ("validate", str(fx.fill)),
            ("build", str(fx.fill), "--out", "x"),
        ):
            with self.subTest(command=argv[0]):
                self.assertEqual(run_forms(*argv, "--format", "yaml").rc, 2)

    def test_flags_belong_to_their_commands(self):
        fx = self.fixture("flat")
        self.assertEqual(run_forms("preflight", str(fx.spec), "--out", "x").rc, 2)
        self.assertEqual(run_forms("validate", str(fx.fill), "--flatten").rc, 2)
        self.assertEqual(run_forms("validate", str(fx.fill), "--out-dir", "x").rc, 2)

    def test_optional_double_dash_separator(self):
        fx = self.fixture("flat")
        self.assertEqual(run_forms("preflight", "--", str(fx.spec)).rc, 0)


class TestImportHygiene(unittest.TestCase):
    def test_help_and_agentic_do_not_import_pymupdf(self):
        code = (
            "import io, sys, contextlib\n"
            "from forms.cli import main\n"
            "for argv in (['--help'], ['--agentic', '--agentic-format', 'json']):\n"
            "    with contextlib.redirect_stdout(io.StringIO()):\n"
            "        try:\n"
            "            main(argv)\n"
            "        except SystemExit:\n"
            "            pass\n"
            "bad = [m for m in ('pymupdf', 'fitz') if m in sys.modules]\n"
            "print('LOADED=' + ','.join(bad))\n"
        )
        result = run_module(code=code)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], "LOADED=")

    def test_no_future_warning_on_stderr_for_a_real_run(self):
        import tempfile

        from tests.forms_tests.fixtures_build import write_fixture

        with tempfile.TemporaryDirectory() as tmp:
            fx = write_fixture(tmp, "flat")
            for argv in (
                ("preflight", str(fx.spec), "--format", "json"),
                ("inspect", str(fx.pdf)),
                (
                    "build",
                    str(fx.fill),
                    "--spec",
                    str(fx.spec),
                    "--out",
                    str(fx.out()),
                    "--format",
                    "json",
                ),
                (
                    "validate",
                    str(fx.fill),
                    str(fx.out()),
                    "--spec",
                    str(fx.spec),
                    "--format",
                    "json",
                ),
            ):
                with self.subTest(command=argv[0]):
                    result = run_module(*argv)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stderr, "")

    def test_fitz_is_never_imported(self):
        code = (
            "import sys\n"
            "from forms.cli import main\n"
            "import io, contextlib, tempfile\n"
            "from tests.forms_tests.fixtures_build import write_fixture\n"
            "with tempfile.TemporaryDirectory() as d:\n"
            "    fx = write_fixture(d, 'flat')\n"
            "    with contextlib.redirect_stdout(io.StringIO()):\n"
            "        main(['preflight', str(fx.spec)])\n"
            "print('fitz' in sys.modules)\n"
        )
        result = run_module(code=code)
        self.assertEqual(result.stdout.strip().splitlines()[-1], "False", result.stderr)

    def test_module_entry_point_runs(self):
        result = run_module("--help")
        self.assertEqual(result.returncode, 0)
        for command in ("inspect", "preflight", "validate", "build"):
            self.assertIn(command, result.stdout)


class TestTextLinesNeverShowValues(FormsCase):
    def test_summary_lines_match_the_documented_shape(self):
        fx = self.fixture("flat")
        for argv, name in (
            (("preflight", str(fx.spec)), "preflight"),
            (("validate", str(fx.fill), "--spec", str(fx.spec)), "validate"),
        ):
            with self.subTest(command=name):
                last = run_forms(*argv).out.splitlines()[-1]
                self.assertRegex(last, rf"^forms {name}: \d+ error, \d+ warn$")

    def test_every_text_line_has_the_documented_shape(self):
        fx = self.fixture("flat")
        for line in run_forms("preflight", str(fx.spec)).out.splitlines()[:-1]:
            self.assertRegex(line, r"^(ERROR|WARN|INFO) [EWI]_[A-Z_]+ \S+: ")
        self.assertTrue(re.search(r"INFO I_LABEL_MAP", run_forms("preflight", str(fx.spec)).out))


class TestFormsNoSubcommand(NoSubcommandContractMixin, unittest.TestCase):
    MODULE_PATH = "forms.cli"
    EXPECTED_RC = 0
    EXPECTED_STREAM = "stdout"


class TestFormsSeparator(SeparatorContractMixin, unittest.TestCase):
    MODULE_PATH = "forms.cli"
    APP_ID = "forms"


if __name__ == "__main__":
    unittest.main()
