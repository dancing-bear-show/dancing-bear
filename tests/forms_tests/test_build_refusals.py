"""build.py / `forms build`: refusals, private files and output aliasing."""

from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path

from core.cli_errors import UsageError
from forms.build import build as build_api
from forms.build import check
from forms.fillfile import load_fill
from forms.report import Report
from forms.spec import load_spec
from tests.forms_tests.fixtures_build import Fixture
from tests.forms_tests.fixtures_build_cases import BuildCase, error_report
from tests.forms_tests.fixtures_case import patch_used, run_forms


def listing(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


class TestRefusals(BuildCase):
    def assertRefused(
        self, fx: Fixture, result, before: list[str], code: str | None = None
    ) -> None:
        self.assertEqual(result.rc, 1, result.out)
        if code:
            self.assertIn(code, result.codes())
        self.assertFalse(fx.out().exists())
        self.assertEqual(listing(fx.root), before)

    def test_missing_required_value_writes_nothing(self):
        fx = self.fixture("flat", member_name=None)
        before = listing(fx.root)
        self.assertRefused(fx, self.build(fx), before, "E_MISSING_REQUIRED")

    def test_bad_value_writes_nothing(self):
        fx = self.fixture("flat", signed_on="2026-02-30")
        before = listing(fx.root)
        self.assertRefused(fx, self.build(fx), before, "E_BAD_VALUE")

    def test_preflight_error_writes_nothing(self):
        fx = self.fixture("flat")
        fx.spec.write_text(
            fx.spec.read_text(encoding="utf-8").replace("pdf: lastName", "pdf: lastNam"),
            encoding="utf-8",
        )
        before = listing(fx.root)
        self.assertRefused(fx, self.build(fx), before, "E_UNRESOLVED")

    def test_zero_widget_template_writes_nothing(self):
        fx = self.fixture("zero")
        before = listing(fx.root)
        self.assertRefused(fx, self.build(fx), before, "E_NO_WIDGETS")

    def test_missing_attachment_writes_nothing(self):
        fx = self.fixture("flat")
        os.remove(fx.attachments[0])
        before = listing(fx.root)
        self.assertRefused(fx, self.build(fx), before, "E_ATTACHMENT_MISSING")

    def test_warning_refuses_only_under_strict(self):
        fx = self.fixture("flat", membr_name="typo")
        before = listing(fx.root)
        self.assertRefused(fx, self.build(fx, "--strict"), before, "W_UNKNOWN_KEY")
        loose = self.build(fx)
        self.assertEqual(loose.rc, 0, loose.out)
        self.assertTrue(fx.out().exists())

    def test_check_runs_the_fit_gate_and_writes_nothing(self):
        fx = self.fixture("flat", member_name="W" * 60)
        text = fx.spec.read_text(encoding="utf-8").replace(
            "required: true, max_len: 30", "required: true"
        )
        fx.spec.write_text(text, encoding="utf-8")
        before = listing(fx.root)
        report = check(load_spec(fx.spec), load_fill(fx.fill), strict=False)
        self.assertEqual([f.field for f in report.errors()], ["member_name"])
        self.assertEqual([f.code for f in report.errors()], ["E_TRUNCATED"])
        self.assertEqual(listing(fx.root), before)

    def test_check_is_clean_for_a_good_fill_and_stops_at_pre_errors(self):
        fx = self.fixture("flat")
        self.assertEqual(check(load_spec(fx.spec), load_fill(fx.fill)).errors(), [])
        os.remove(fx.attachments[0])
        codes = [f.code for f in check(load_spec(fx.spec), load_fill(fx.fill)).errors()]
        self.assertEqual(codes, ["E_ATTACHMENT_MISSING"])

    def test_pre_write_fit_gate_refuses_a_value_too_wide_for_its_box(self):
        fx = self.fixture("flat", member_name="W" * 60)
        text = fx.spec.read_text(encoding="utf-8").replace(
            "required: true, max_len: 30", "required: true"
        )
        fx.spec.write_text(text, encoding="utf-8")
        before = listing(fx.root)
        result = self.build(fx)
        self.assertRefused(fx, result, before, "E_TRUNCATED")
        self.assertEqual([f["field"] for f in result.find("E_TRUNCATED")], ["member_name"])

    def test_unplannable_value_names_its_kind_and_reason_in_the_message(self):
        # PRE normally stops a bad value first; let it through to reach the build-time plan
        fx = self.fixture("flat", signed_on="2026-02-30", member_name=["a", "b"])
        before = listing(fx.root)
        with patch_used("forms.build", "validate_pre", "forms.rules", return_value=Report("v")):
            result = self.api(fx)
        self.assertFalse(result.written)
        found = {f.field: f for f in result.report.findings if f.code == "E_BAD_VALUE"}
        self.assertEqual(found["signed_on"].message, "value invalid for kind date: format")
        self.assertEqual(found["member_name"].message, "value invalid for kind text: not_scalar")
        self.assertNotIn("-", [f.message.rsplit(" ", 1)[-1] for f in found.values()])
        self.assertEqual(listing(fx.root), before)

    def test_value_that_fits_is_not_refused(self):
        fx = self.fixture("flat", member_name="W" * 30)
        self.assertEqual(self.build(fx).rc, 0)

    def test_out_is_required(self):
        fx = self.fixture("flat")
        result = run_forms("build", str(fx.fill), "--spec", str(fx.spec))
        self.assertEqual(result.rc, 2)

    def test_api_refusal_result(self):
        fx = self.fixture("flat", member_name=None)
        result = self.api(fx)
        self.assertFalse(result.written)
        self.assertFalse(fx.out().exists())
        self.assertIn("E_MISSING_REQUIRED", [f.code for f in result.report.findings])


def mode(path: str | Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class TestPrivateFiles(BuildCase):
    """Files holding filled values are owner-only whatever the umask, with unpredictable temp names."""

    def setUp(self) -> None:
        super().setUp()
        old = os.umask(0o022)  # a permissive umask: default-created files would be 0644
        self.addCleanup(os.umask, old)

    def test_output_bak_and_render_pngs_are_owner_only(self):
        fx = self.fixture("flat")
        self.build(fx)
        self.assertEqual(mode(fx.out()), 0o600)
        Path(f"{fx.out()}.bak").write_bytes(b"old")
        os.chmod(
            f"{fx.out()}.bak", 0o644
        )  # an existing, world-readable backup is replaced, not kept
        self.rewrite_fill(fx, member_name="Second")
        renders = fx.root / "png"
        self.assertTrue(self.api(fx, render_dir=str(renders)).written)
        self.assertEqual(mode(f"{fx.out()}.bak"), 0o600)
        self.assertEqual(mode(fx.out()), 0o600)
        pngs = sorted(renders.glob("*.png"))
        self.assertTrue(pngs)
        self.assertEqual({mode(p) for p in pngs}, {0o600})

    def test_sidecars_are_owner_only_including_the_bak_copy(self):
        """Neuter: write_sidecar's 0o600 open, or _copy_private for the .bak sidecar."""
        fx = self.fixture("flat")
        self.build(fx)
        out_sc = f"{fx.out()}.forms.json"
        self.assertEqual(mode(out_sc), 0o600)
        os.chmod(out_sc, 0o644)  # a sidecar left world-readable by an older run
        self.rewrite_fill(fx, member_name="Second")
        self.assertTrue(self.api(fx).written)
        self.assertEqual(mode(out_sc), 0o600)
        self.assertEqual(mode(f"{fx.out()}.bak.forms.json"), 0o600)

    def test_failed_pair_pdf_is_owner_only(self):
        fx = self.fixture("flat")
        with patch_used(
            "forms.build", "validate_post", "forms.readback", return_value=error_report()
        ):
            self.api(fx)
        self.assertEqual(mode(f"{fx.out()}.failed"), 0o600)

    def test_temp_pdf_is_owner_only_while_it_holds_values(self):
        fx = self.fixture("flat")
        seen: list[int] = []

        def spy(spec, fill, pdf_path, **kw):
            seen.append(mode(pdf_path))
            return Report("validate")

        with patch_used("forms.build", "validate_post", "forms.readback", side_effect=spy):
            self.api(fx)
        self.assertEqual(seen, [0o600])

    def test_temp_name_is_not_the_predictable_pid_name_and_a_planted_symlink_is_not_followed(self):
        fx = self.fixture("flat")
        victim = fx.root / "victim.txt"
        victim.write_text("untouched", encoding="utf-8")
        planted = Path(f"{fx.out()}.tmp-{os.getpid()}")
        planted.symlink_to(victim)
        seen: list[str] = []

        def spy(spec, fill, pdf_path, **kw):
            seen.append(pdf_path)
            return Report("validate")

        with patch_used("forms.build", "validate_post", "forms.readback", side_effect=spy):
            result = self.api(fx)
        self.assertTrue(result.written)
        self.assertNotEqual(seen[0], str(planted))
        self.assertEqual(victim.read_text(encoding="utf-8"), "untouched")
        self.assertTrue(planted.is_symlink())


class TestOutAliasing(BuildCase):
    def test_out_aliasing_an_input_is_a_usage_error_and_touches_nothing(self):
        fx = self.fixture("flat")
        targets = {
            "template": fx.pdf,
            "spec": fx.spec,
            "fill": fx.fill,
            "attachment": fx.attachments[0],
        }
        for label, target in targets.items():
            with self.subTest(label):
                before_bytes = target.read_bytes()
                before = listing(fx.root)
                result = run_forms(
                    "build", str(fx.fill), "--spec", str(fx.spec), "--out", str(target)
                )
                self.assertEqual(result.rc, 2, result.out + result.err)
                self.assertEqual(target.read_bytes(), before_bytes)
                self.assertEqual(listing(fx.root), before)

    def test_symlink_to_the_template_is_still_an_alias(self):
        fx = self.fixture("flat")
        link = fx.root / "link.pdf"
        os.symlink(fx.pdf, link)
        before = fx.pdf.read_bytes()
        result = run_forms("build", str(fx.fill), "--spec", str(fx.spec), "--out", str(link))
        self.assertEqual(result.rc, 2)
        self.assertEqual(fx.pdf.read_bytes(), before)

    def fill_copy(self, fx: Fixture, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fx.fill.read_bytes())
        return path

    def test_an_input_that_is_a_derived_output_path_is_refused(self):
        fx = self.fixture("flat")
        out = fx.root / "mine.pdf"
        for suffix in (".bak", ".failed", ".forms.json", ".bak.forms.json", ".failed.forms.json"):
            with self.subTest(suffix):
                alias = self.fill_copy(fx, fx.root / f"mine.pdf{suffix}")
                before = alias.read_bytes()
                with self.assertRaises(UsageError):
                    build_api(load_spec(fx.spec), load_fill(str(alias)), str(out))
                self.assertEqual(alias.read_bytes(), before)
                self.assertFalse(out.exists())
                alias.unlink()

    def test_an_input_that_is_a_render_png_is_refused(self):
        fx = self.fixture("flat")
        pngs = fx.root / "pngs"
        alias = self.fill_copy(fx, pngs / "field-1.png")
        with self.assertRaises(UsageError):
            build_api(
                load_spec(fx.spec), load_fill(str(alias)), str(fx.out()), render_dir=str(pngs)
            )
        self.assertFalse(fx.out().exists())

    def test_a_distinct_existing_output_is_not_an_alias(self):
        fx = self.fixture("flat")
        self.assertEqual(self.build(fx).rc, 0)
        self.assertEqual(self.build(fx).rc, 0)

    def test_api_raises_usage_error(self):
        fx = self.fixture("flat")
        with self.assertRaises(UsageError):
            self.api(fx, out=fx.pdf)


if __name__ == "__main__":
    unittest.main()
