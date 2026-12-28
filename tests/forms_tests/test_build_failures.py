"""build.py / `forms build`: strict warnings, render, post and write failures."""

from __future__ import annotations

import json
import os
import unittest
import unittest.mock as mock
from pathlib import Path

from core.fileutil import file_sha256
from forms.report import Report
from tests.forms_tests.fixtures_build import Fixture
from tests.forms_tests.fixtures_build_cases import BuildCase, error_report
from tests.forms_tests.fixtures_case import patch_used, run_forms
from tests.forms_tests.fixtures_read import text_values


class TestStrictPostWarning(BuildCase):
    """--strict promotes a POST warning to a failure BEFORE <out> is replaced."""

    def warning_post(self):
        report = Report("validate")
        report.add("warn", "W_UNMAPPED", "some_field", pdf="x")
        return patch_used("forms.build", "validate_post", "forms.readback", return_value=report)

    def test_strict_keeps_the_previous_pair_and_fails(self):
        """Neuter: build's `staged.errors(strict)` back to `staged.errors()`."""
        fx = self.fixture("flat")
        self.build(fx)
        before = fx.out().read_bytes()
        self.rewrite_fill(fx, member_name="Second")
        with self.warning_post():
            result = self.api(fx, strict=True)
        self.assertFalse(result.written)
        self.assertEqual(fx.out().read_bytes(), before)
        self.assertFalse(Path(f"{fx.out()}.bak").exists())
        self.assertTrue(result.failed_path and Path(result.failed_path).exists())
        self.assertEqual(result.report.exit_code(strict=True), 1)

    def test_cli_strict_exits_one_and_lenient_promotes(self):
        fx = self.fixture("flat")
        with self.warning_post():
            strict = self.build(fx, "--strict")
        self.assertEqual(strict.rc, 1, strict.out)
        self.assertFalse(fx.out().exists())
        with self.warning_post():
            lenient = self.build(fx)
        self.assertEqual(lenient.rc, 0, lenient.out)
        self.assertTrue(fx.out().exists())


class TestRenderFailure(BuildCase):
    """The new pair is promoted before --render-dir runs; a render failure must not hide that."""

    def failing_render(self, exc: BaseException):
        return patch_used("forms.build", "_render", "forms.build", side_effect=exc)

    def test_a_render_failure_warns_and_keeps_the_written_pair(self):
        """Neuter: the try/except in build._render_after_promote."""
        fx = self.fixture("flat")
        boom = "SECRET-RENDER-TEXT"
        for exc in (OSError(boom), RuntimeError(boom), ValueError(boom)):
            with self.subTest(exc=type(exc).__name__), self.failing_render(exc):
                result = self.api(fx, render_dir=str(fx.root / "png"))
            self.assertTrue(result.written)
            self.assertTrue(fx.out().exists())
            self.assertEqual(text_values(fx.out())["lastName"], "Testperson")
            warned = [f for f in result.report.findings if f.code == "W_RENDER"]
            self.assertEqual([f.level for f in warned], ["warn"])
            self.assertIn(type(exc).__name__, warned[0].message)
            self.assertNotIn(boom, warned[0].message)
            self.assertEqual(result.report.exit_code(strict=True), 0)

    def test_cli_exits_zero_and_reports_the_warning(self):
        fx = self.fixture("flat")
        boom = "SECRET-RENDER-TEXT"
        with self.failing_render(RuntimeError(boom)):
            result = self.build(fx, "--render-dir", str(fx.root / "png"))
        self.assertEqual(result.rc, 0, result.out + result.err)
        self.assertIn("W_RENDER", result.codes())
        self.assertNotIn(boom, result.out + result.err)
        checked = run_forms("validate", str(fx.fill), str(fx.out()), "--spec", str(fx.spec))
        self.assertEqual(checked.rc, 0, checked.out + checked.err)

    def test_an_unexpected_render_error_still_reaches_run_guarded(self):
        fx = self.fixture("flat")
        with self.failing_render(KeyError("x")):
            result = self.build(fx, "--render-dir", str(fx.root / "png"))
        self.assertEqual(result.rc, 3)


class TestPostFailure(BuildCase):
    def failing_post(self):
        return patch_used(
            "forms.build", "validate_post", "forms.readback", return_value=error_report()
        )

    def test_post_failure_leaves_out_and_sidecar_byte_identical_and_keeps_failed_pair(self):
        fx = self.fixture("flat")
        self.build(fx)
        pdf_before, side_before = fx.out().read_bytes(), Path(f"{fx.out()}.forms.json").read_bytes()
        self.rewrite_fill(fx, member_name="Rejected")
        with self.failing_post():
            result = self.api(fx)
        self.assertFalse(result.written)
        self.assertEqual(fx.out().read_bytes(), pdf_before)
        self.assertEqual(Path(f"{fx.out()}.forms.json").read_bytes(), side_before)
        self.assertEqual(result.failed_path, f"{fx.out()}.failed")
        self.assertEqual(text_values(f"{fx.out()}.failed")["lastName"], "Rejected")
        self.assertTrue(Path(f"{fx.out()}.failed.forms.json").exists())
        self.assertIn("E_READBACK", [f.code for f in result.report.findings])

    def test_post_failure_through_the_cli_exits_one(self):
        fx = self.fixture("flat")
        with self.failing_post():
            result = self.build(fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_READBACK", result.codes())
        self.assertFalse(fx.out().exists())
        self.assertTrue(Path(f"{fx.out()}.failed").exists())

    def test_failure_with_no_previous_output_creates_no_out(self):
        fx = self.fixture("flat")
        with self.failing_post():
            self.api(fx)
        self.assertFalse(fx.out().exists())
        self.assertFalse(Path(f"{fx.out()}.forms.json").exists())
        self.assertFalse(Path(f"{fx.out()}.bak").exists())

    def test_each_failed_build_overwrites_the_failed_pair(self):
        fx = self.fixture("flat")
        for name in ("First", "Second"):
            self.rewrite_fill(fx, member_name=name)
            with self.failing_post():
                self.api(fx)
        self.assertEqual(text_values(f"{fx.out()}.failed")["lastName"], "Second")

    def test_a_later_successful_build_removes_the_stale_failed_pair(self):
        fx = self.fixture("flat")
        self.rewrite_fill(fx, member_name="Rejected")
        with self.failing_post():
            self.api(fx)
        failed, failed_sc = Path(f"{fx.out()}.failed"), Path(f"{fx.out()}.failed.forms.json")
        self.assertTrue(failed.exists() and failed_sc.exists())
        self.rewrite_fill(fx, member_name="Accepted")
        self.assertTrue(self.api(fx).written)
        self.assertFalse(failed.exists())
        self.assertFalse(failed_sc.exists())

    def test_a_refused_build_keeps_the_failed_pair_for_inspection(self):
        fx = self.fixture("flat")
        with self.failing_post():
            self.api(fx)
        self.rewrite_fill(fx, member_name=None)  # refused at PRE: nothing is built or promoted
        self.assertEqual(self.build(fx).rc, 1)
        self.assertTrue(Path(f"{fx.out()}.failed").exists())

    def test_failed_build_leaves_no_tmp_files(self):
        fx = self.fixture("flat")
        with self.failing_post():
            self.api(fx)
        self.assertEqual(sorted(n for n in os.listdir(fx.root) if "tmp" in n), [])

    def test_post_runs_on_the_temp_pair_not_on_out(self):
        fx = self.fixture("flat")
        seen: list[str] = []

        def spy(spec, fill, pdf_path, **kw):
            seen.append(pdf_path)
            seen.append(str(kw.get("sidecar_path")))
            return Report("validate")

        with patch_used("forms.build", "validate_post", "forms.readback", side_effect=spy):
            self.api(fx)
        self.assertNotEqual(seen[0], str(fx.out()))
        self.assertNotEqual(seen[1], f"{fx.out()}.forms.json")
        self.assertTrue(seen[1].endswith(".forms.json"))


class TestWriteFailures(BuildCase):
    def failing_replace(self, fail_for):
        real = os.replace

        def fake(src, dst, *a, **kw):
            if fail_for(os.path.realpath(str(dst))):
                raise OSError("injected")
            return real(src, dst, *a, **kw)

        return mock.patch("os.replace", side_effect=fake)

    def test_failure_replacing_the_pdf_leaves_the_previous_pair_intact(self):
        fx = self.fixture("flat")
        self.build(fx)
        pdf_before, side_before = fx.out().read_bytes(), Path(f"{fx.out()}.forms.json").read_bytes()
        self.rewrite_fill(fx, member_name="Never")
        out = os.path.realpath(str(fx.out()))
        with self.failing_replace(lambda dst: dst == out):
            result = self.api(fx)
        self.assertFalse(result.written)
        self.assertEqual(fx.out().read_bytes(), pdf_before)
        self.assertEqual(Path(f"{fx.out()}.forms.json").read_bytes(), side_before)
        self.rewrite_fill(fx)
        self.assertEqual(self.post(fx).rc, 0)  # the surviving pair is still a consistent, valid one

    def test_interrupt_while_staging_the_restore_copy_leaves_no_temp_file(self):
        from forms import build as build_module

        fx = self.fixture("flat")
        self.build(fx)
        self.rewrite_fill(fx, member_name="Never")
        real = build_module._copy_private
        calls: list[str] = []

        def interrupt_on_restore(src: str, dst: str) -> None:
            calls.append(dst)
            if os.path.basename(dst).startswith(f"{fx.out().name}.tmp-"):
                raise KeyboardInterrupt  # the restore temp is the only tmp-named copy target
            real(src, dst)

        with mock.patch.object(build_module, "_copy_private", side_effect=interrupt_on_restore):
            with self.assertRaises(KeyboardInterrupt):
                self.api(fx)
        self.assertTrue(calls, "the restore copy was never attempted")
        leftovers = [n for n in os.listdir(fx.root) if ".tmp-" in n]
        self.assertEqual(leftovers, [])

    def test_failure_replacing_the_sidecar_restores_the_previous_output(self):
        fx = self.fixture("flat")
        self.build(fx)
        pdf_before, side_before = fx.out().read_bytes(), Path(f"{fx.out()}.forms.json").read_bytes()
        self.rewrite_fill(fx, member_name="Never")
        side = os.path.realpath(f"{fx.out()}.forms.json")
        with self.failing_replace(lambda dst: dst == side):
            result = self.api(fx)
        self.assertFalse(result.written)
        self.assertIn("E_WRITE", [f.code for f in result.report.findings])
        self.assertEqual(fx.out().read_bytes(), pdf_before)
        self.assertEqual(Path(side).read_bytes(), side_before)

    def test_failure_replacing_the_sidecar_with_no_previous_removes_the_new_output(self):
        fx = self.fixture("flat")
        side = os.path.realpath(f"{fx.out()}.forms.json")
        with self.failing_replace(lambda dst: dst == side):
            result = self.api(fx)
        self.assertFalse(result.written)
        self.assertIn("E_WRITE", [f.code for f in result.report.findings])
        self.assertFalse(fx.out().exists())
        self.assertFalse(Path(side).exists())

    def replace_failing_on(self, targets: dict[str, int]):
        """os.replace that raises for ``dst`` from its Nth call on (1 = every call)."""
        real = os.replace
        calls: dict[str, int] = {}

        def fake(src, dst, *a, **kw):
            key = os.path.realpath(str(dst))
            calls[key] = calls.get(key, 0) + 1
            if key in targets and calls[key] >= targets[key]:
                raise OSError("injected")
            return real(src, dst, *a, **kw)

        return mock.patch("os.replace", side_effect=fake)

    def assertNoMismatchedPair(self, fx: Fixture) -> None:
        """Either no PDF, no sidecar, or a sidecar whose pdf_sha256 is the PDF's."""
        out, side = fx.out(), Path(f"{fx.out()}.forms.json")
        if out.exists() and side.exists():
            self.assertEqual(
                json.loads(side.read_text(encoding="utf-8"))["pdf_sha256"], file_sha256(out)
            )

    def test_sidecar_and_restore_both_failing_never_leaves_a_new_pdf_with_the_old_sidecar(self):
        fx = self.fixture("flat")
        self.build(fx)
        first_pdf = fx.out().read_bytes()
        first_sidecar = Path(f"{fx.out()}.forms.json").read_bytes()
        self.rewrite_fill(fx, member_name="Never")
        out = os.path.realpath(str(fx.out()))
        side = os.path.realpath(f"{fx.out()}.forms.json")
        # the 1st replace onto <out> is the promote, the 2nd is the rollback
        with self.replace_failing_on({side: 1, out: 2}):
            result = self.api(fx)
        self.assertFalse(result.written)
        self.assertIn("E_WRITE", [f.code for f in result.report.findings])
        self.assertNoMismatchedPair(fx)
        self.assertFalse(fx.out().exists())
        # the previous pair survives, whole, as .bak
        self.assertEqual(Path(f"{fx.out()}.bak").read_bytes(), first_pdf)
        self.assertEqual(Path(f"{fx.out()}.bak.forms.json").read_bytes(), first_sidecar)
        self.assertEqual([n for n in os.listdir(fx.root) if "tmp" in n or "restore" in n], [])

    def test_failure_staging_the_backup_leaves_the_previous_pair_untouched(self):
        fx = self.fixture("flat")
        self.build(fx)
        pdf_before, side_before = fx.out().read_bytes(), Path(f"{fx.out()}.forms.json").read_bytes()
        self.rewrite_fill(fx, member_name="Never")
        from forms import build as build_mod

        real, calls = build_mod._private_temp, []

        def flaky(out):  # 1st call allocates the temp PDF; 2nd stages the restore copy
            calls.append(out)
            if len(calls) == 2:
                raise OSError("injected")
            return real(out)

        with mock.patch.object(build_mod, "_private_temp", side_effect=flaky):
            result = self.api(fx)
        self.assertFalse(result.written)
        self.assertIn("E_WRITE", [f.code for f in result.report.findings])
        self.assertEqual(fx.out().read_bytes(), pdf_before)
        self.assertEqual(Path(f"{fx.out()}.forms.json").read_bytes(), side_before)
        self.assertEqual([n for n in os.listdir(fx.root) if "tmp" in n or "restore" in n], [])

    def test_a_stale_bak_sidecar_does_not_outlive_a_previous_pair_that_had_none(self):
        fx = self.fixture("flat")
        self.build(fx)
        os.remove(f"{fx.out()}.forms.json")  # the previous output has no sidecar
        stale = Path(f"{fx.out()}.bak.forms.json")
        stale.write_text("{}", encoding="utf-8")  # left by some earlier generation
        self.rewrite_fill(fx, member_name="Second")
        self.assertTrue(self.api(fx).written)
        self.assertFalse(stale.exists())

    def test_write_failure_through_the_cli_reports_e_write_and_exits_one(self):
        fx = self.fixture("flat")
        side = os.path.realpath(f"{fx.out()}.forms.json")
        with self.failing_replace(lambda dst: dst == side):
            result = self.build(fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_WRITE", result.codes())


if __name__ == "__main__":
    unittest.main()
