"""build.py / `forms build`: refusals, staging, promotion, backups, aliasing, sidecar."""

from __future__ import annotations

import json
import os
import stat
import string
import unittest
import unittest.mock as mock
from pathlib import Path

import pymupdf

from core.cli_errors import UsageError
from core.fileutil import file_sha256
from forms.build import BuildResult, check
from forms.build import build as build_api
from forms.fillfile import load_fill
from forms.report import MESSAGES, Report
from forms.spec import load_spec
from tests.forms_tests.fixtures_build import Fixture, make_attachment
from tests.forms_tests.fixtures_case import FormsCase, patch_used, run_forms
from tests.forms_tests.fixtures_defs import EXPECTED_FLAT_TEXT, FLAT_UNUSED_SLOT_FIELDS
from tests.forms_tests.fixtures_read import (
    mutated_copy,
    read_widgets,
    rewrite_template,
    text_values,
    widget_near_word,
    widget_xref,
)


def listing(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def error_report(code: str = "E_READBACK") -> Report:
    """A one-error report whose message renders from the registered template."""
    names = [f for _, f, _, _ in string.Formatter().parse(MESSAGES[code]) if f]
    report = Report("validate")
    report.add("error", code, "member_name", **dict.fromkeys(names, 1))
    return report


class BuildCase(FormsCase):
    def api(self, fx: Fixture, out: Path | None = None, **kw) -> BuildResult:
        return build_api(load_spec(fx.spec), load_fill(fx.fill), str(out or fx.out()), **kw)

    def rewrite_fill(self, fx: Fixture, **overrides) -> None:
        from tests.forms_tests.fixtures_build import dump_fill, fill_data

        fx.fill.write_text(dump_fill(fill_data(fx.name, **overrides)), encoding="utf-8")


class TestSuccessfulBuild(BuildCase):
    def test_flat_form_reads_back_every_value(self):
        fx = self.fixture("flat")
        result = self.build(fx)
        self.assertEqual(result.rc, 0, result.out)
        values = text_values(fx.out())
        for name, want in EXPECTED_FLAT_TEXT.items():
            self.assertEqual(values[name], want, name)

    def test_unused_slots_are_empty(self):
        fx = self.fixture("flat")
        self.build(fx)
        values = text_values(fx.out())
        for name in FLAT_UNUSED_SLOT_FIELDS:
            self.assertEqual(values[name], "", name)

    def test_checkbox_and_choice_states(self):
        fx = self.fixture("flat")
        self.build(fx)
        self.assertEqual(widget_near_word(fx.out(), "No").state, "Yes")
        self.assertEqual(widget_near_word(fx.out(), "Self").state, "Choice1")
        self.assertEqual(widget_near_word(fx.out(), "Spouse").state, "Off")
        self.assertEqual(widget_near_word(fx.out(), "Agree").state, "Yes")

    def test_per_option_choice_ticks_only_the_chosen_widget(self):
        fx = self.fixture("flat")
        self.build(fx)
        states = {
            w.name: w.state for w in read_widgets(fx.out()) if w.name.startswith("2.other_plan")
        }
        self.assertEqual(states, {"2.other_plan_yes": "Off", "2.other_plan_no": "Yes"})

    def test_attachments_are_appended_in_order(self):
        fx = self.fixture("flat")
        self.build(fx)
        with pymupdf.open(str(fx.out())) as doc:
            self.assertEqual(doc.page_count, 3)
            self.assertIn("attachment a page 1", doc[1].get_text())
            self.assertIn("attachment b page 1", doc[2].get_text())

    def test_attachment_order_follows_the_fill_not_the_filename(self):
        fx = self.fixture("flat", attachments=["receipts/receipt-2.pdf", "receipts/receipt-1.pdf"])
        # the fixture tags attachments by position in the fill; pin the tags to the file names
        make_attachment(fx.root / "receipts/receipt-1.pdf", tag="a")
        make_attachment(fx.root / "receipts/receipt-2.pdf", tag="b")
        self.build(fx)
        with pymupdf.open(str(fx.out())) as doc:
            self.assertIn("attachment b page 1", doc[1].get_text())
            self.assertIn("attachment a page 1", doc[2].get_text())

    def test_multi_page_attachment(self):
        fx = self.fixture("flat")
        make_attachment(fx.root / "receipts" / "receipt-1.pdf", pages=3, tag="m")
        self.assertEqual(self.build(fx).rc, 0)
        with pymupdf.open(str(fx.out())) as doc:
            self.assertEqual(doc.page_count, 1 + 3 + 1)

    def test_comb_stride_radio_and_option_forms(self):
        comb = self.fixture("comb")
        self.assertEqual(self.build(comb).rc, 0)
        self.assertEqual(text_values(comb.out())["member_id"], "AB123456")
        stride = self.fixture("stride")
        self.assertEqual(self.build(stride).rc, 0)
        got = text_values(stride.out())
        self.assertEqual(
            {k: got[k] for k in ("f1_03[0]", "f1_11[0]", "f1_19[0]", "fee_a", "fee_b", "fee_c2")},
            {
                "f1_03[0]": "A1",
                "f1_11[0]": "B2",
                "f1_19[0]": "",
                "fee_a": "50.00",
                "fee_b": "7.50",
                "fee_c2": "",
            },
        )
        radio = self.fixture("radio")
        self.assertEqual(self.build(radio).rc, 0)
        self.assertEqual(
            {w.name + str(i): w.state for i, w in enumerate(read_widgets(radio.out()))},
            {"pay_method0": "Off", "pay_method1": "c2", "pay_method2": "Off"},
        )
        option = self.fixture("option")
        self.assertEqual(self.build(option).rc, 0)
        self.assertEqual(
            {w.name: w.state for w in read_widgets(option.out())},
            {"opt_mail": "Off", "opt_pickup": "Yes", "opt_courier": "Off"},
        )

    def test_xfa_form_builds_with_a_dropped_xfa_warning_even_under_strict(self):
        fx = self.fixture("xfa")
        result = self.build(fx, "--strict")
        self.assertEqual(result.rc, 0, result.out)
        self.assertEqual([f["level"] for f in result.find("W_XFA_DROPPED")], ["warn"])
        values = text_values(fx.out())
        self.assertEqual(sorted(values.values()), ["alpha", "bravo", "charlie"])

    def test_json_report_is_ok_and_lists_infos(self):
        fx = self.fixture("flat")
        data = self.build(fx).json()
        self.assertEqual((data["command"], data["ok"], data["errors"]), ("build", True, 0))

    def test_api_result_fields(self):
        fx = self.fixture("flat")
        result = self.api(fx)
        self.assertTrue(result.written)
        self.assertEqual(result.out_path, str(fx.out()))
        self.assertEqual(result.sidecar_path, f"{fx.out()}.forms.json")
        self.assertIsNone(result.backup_path)
        self.assertIsNone(result.failed_path)
        self.assertGreater(result.fields_written, 15)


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


class TestPrefilledTemplate(BuildCase):
    def test_stale_template_values_in_unused_slots_and_checkboxes_are_cleared(self):
        fx = self.fixture("flat", agree="no")

        def prefill(doc: pymupdf.Document) -> None:
            for name in FLAT_UNUSED_SLOT_FIELDS:
                doc.xref_set_key(widget_xref(fx.pdf, name), "V", "(stale)")
            doc.xref_set_key(widget_xref(fx.pdf, "7.agree"), "AS", "/Yes")

        rewrite_template(fx, prefill)
        self.assertEqual(text_values(fx.pdf)["3.item_date.2"], "stale")
        result = self.build(fx)
        self.assertEqual(result.rc, 0, result.out)
        values = text_values(fx.out())
        for name in FLAT_UNUSED_SLOT_FIELDS:
            self.assertEqual(values[name], "", name)
        self.assertEqual(widget_near_word(fx.out(), "Agree").state, "Off")


class TestTemplateDefaultInUnmappedField(BuildCase):
    """A default /V the template ships in a field the spec leaves alone is not a stale value."""

    def unmapped_default_fixture(self) -> Fixture:
        fx = self.fixture("flat")
        xref = widget_xref(fx.pdf, "signature")
        rewrite_template(fx, lambda doc: doc.xref_set_key(xref, "V", "(Default)"))
        text = fx.spec.read_text(encoding="utf-8").replace("  - signature\n", "")
        fx.spec.write_text(text, encoding="utf-8")  # signature is now unmapped, not ignored
        return fx

    def validate_out(self, fx: Fixture, pdf: Path):
        return run_forms(
            "validate", str(fx.fill), str(pdf), "--spec", str(fx.spec), "--format", "json"
        )

    def test_the_template_default_passes_post_and_is_kept(self):
        """Neuter: the template_values comparison in readback._check_unmapped."""
        fx = self.unmapped_default_fixture()
        result = self.build(fx)
        self.assertEqual(result.rc, 0, result.out)
        self.assertNotIn("E_STALE_VALUE", result.codes())
        self.assertEqual(text_values(fx.out())["signature"], "Default")
        self.assertNotIn("E_STALE_VALUE", self.validate_out(fx, fx.out()).codes())

    def test_a_value_that_differs_from_the_template_default_is_still_stale(self):
        fx = self.unmapped_default_fixture()
        self.assertEqual(self.build(fx).rc, 0)
        xref = widget_xref(fx.out(), "signature")
        bad = mutated_copy(
            fx.out(), fx.root / "changed.pdf", lambda d: d.xref_set_key(xref, "V", "(Changed)")
        )
        result = self.validate_out(fx, bad)
        self.assertIn("E_STALE_VALUE", result.codes())
        self.assertNotIn("Changed", result.out)


class TestPromotion(BuildCase):
    def test_first_build_makes_no_backup(self):
        fx = self.fixture("flat")
        self.build(fx)
        self.assertFalse(Path(f"{fx.out()}.bak").exists())
        self.assertFalse(Path(f"{fx.out()}.bak.forms.json").exists())

    def test_second_build_keeps_the_previous_pair_as_bak(self):
        fx = self.fixture("flat")
        self.build(fx)
        first_pdf, first_sidecar = (
            fx.out().read_bytes(),
            Path(f"{fx.out()}.forms.json").read_bytes(),
        )
        self.rewrite_fill(fx, member_name="Second")
        result = self.api(fx)
        self.assertTrue(result.written)
        self.assertEqual(result.backup_path, f"{fx.out()}.bak")
        self.assertEqual(Path(f"{fx.out()}.bak").read_bytes(), first_pdf)
        self.assertEqual(Path(f"{fx.out()}.bak.forms.json").read_bytes(), first_sidecar)
        self.assertEqual(text_values(fx.out())["lastName"], "Second")
        self.assertEqual(text_values(f"{fx.out()}.bak")["lastName"], "Testperson")

    def test_only_one_previous_generation_is_kept(self):
        fx = self.fixture("flat")
        for name in ("One", "Two", "Three"):
            self.rewrite_fill(fx, member_name=name)
            self.assertTrue(self.api(fx).written)
        self.assertEqual(text_values(f"{fx.out()}.bak")["lastName"], "Two")
        self.assertEqual(text_values(fx.out())["lastName"], "Three")

    def test_new_pair_is_consistent_after_promotion(self):
        fx = self.fixture("flat")
        self.build(fx)
        sidecar = json.loads(Path(f"{fx.out()}.forms.json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar["pdf_sha256"], file_sha256(fx.out()))
        self.assertEqual(self.post(fx).rc, 0)

    def test_no_temp_files_are_left_after_success(self):
        fx = self.fixture("flat")
        self.build(fx)
        self.assertEqual([n for n in os.listdir(fx.root) if "tmp" in n], [])

    def test_temp_files_are_removed_when_the_build_raises(self):
        fx = self.fixture("flat")
        with patch_used(
            "forms.build", "validate_post", "forms.readback", side_effect=RuntimeError("boom")
        ):
            result = self.build(fx)
        self.assertEqual(result.rc, 3)
        self.assertEqual([n for n in os.listdir(fx.root) if "tmp" in n], [])
        self.assertFalse(fx.out().exists())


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


class TestSidecar(BuildCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx = self.fixture("flat")
        self.assertEqual(self.build(self.fx).rc, 0)
        self.path = Path(f"{self.fx.out()}.forms.json")
        self.text = self.path.read_text(encoding="utf-8")
        self.data = json.loads(self.text)

    def test_sidecar_pairs_with_the_exact_pdf_and_template(self):
        self.assertEqual(self.data["pdf_sha256"], file_sha256(self.fx.out()))
        self.assertEqual(self.data["template_sha256"], file_sha256(self.fx.pdf))
        self.assertEqual(self.data["form"], "sample-claim")
        self.assertEqual(self.data["template_pages"], 1)
        self.assertIs(self.data["flattened"], False)

    def test_sidecar_lists_field_names_but_never_values_or_states(self):
        for needle in ("member_name", "lastName", "3.total_claimed.5"):
            self.assertIn(needle, self.text)
        for value in ("Testperson", "AB123456", "1200.50", "1,200.50", "2026-01-15", "Choice1"):
            self.assertNotIn(value, self.text, value)

    def test_attachments_are_recorded_by_index_and_hash_only(self):
        records = self.data["attachments"]
        self.assertEqual([r["index"] for r in records], [1, 2])
        self.assertEqual([r["pages"] for r in records], [1, 1])
        self.assertEqual(records[0]["sha256"], file_sha256(self.fx.attachments[0]))
        for record in records:
            self.assertEqual(len(record["page_sha256"]), record["pages"])
            self.assertEqual(set(record), {"index", "sha256", "pages", "page_sha256"})
        for fragment in ("receipt", "receipts", str(self.fx.root), ".pdf"):
            self.assertNotIn(fragment, self.text.replace("pdf_sha256", ""), fragment)

    def test_image_only_attachments_hash_differently_per_page(self):
        fx = self.fixture("flat", subdir="img", image_attachments=True)
        self.assertEqual(self.build(fx).rc, 0)
        records = json.loads(Path(f"{fx.out()}.forms.json").read_text(encoding="utf-8"))[
            "attachments"
        ]
        self.assertNotEqual(records[0]["page_sha256"], records[1]["page_sha256"])


if __name__ == "__main__":
    unittest.main()
