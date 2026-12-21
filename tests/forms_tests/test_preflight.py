"""preflight.py: every spec <-> blank template code, each with a clean twin."""

from __future__ import annotations

import os
import unittest

import pymupdf

from forms.preflight import preflight
from forms.report import Report
from forms.spec import parse_spec
from forms.textmetrics import text_width
from tests.forms_tests import fixtures_overlay as ov
from tests.forms_tests.fixtures_build import Fixture, template_sha256, write_fixture
from tests.forms_tests.fixtures_case import FormsCase, run_forms, swap
from tests.forms_tests.fixtures_read import cap_text_maxlen, rewrite_template

FAKE_SHA = "a" * 64


class PreflightCase(FormsCase):
    def run_pre(self, name: str = "flat", edit=None, fx: Fixture | None = None) -> Report:
        fx = fx or self.fixture(name)
        text = fx.spec.read_text(encoding="utf-8")
        if edit:
            text = edit(text)
        return preflight(parse_spec(text, source_path=str(fx.spec)))

    def codes(self, report: Report, level: str | None = None) -> list[str]:
        return [f.code for f in report.findings if level is None or f.level == level]

    def assertClean(self, report: Report) -> None:
        self.assertEqual([f.code for f in report.errors(strict=True)], [])


class TestCleanSpecs(PreflightCase):
    def test_every_fixture_spec_is_clean_under_strict(self):
        for name in ("flat", "comb", "radio", "swapped", "stride", "option", "shared", "xfa"):
            with self.subTest(name=name):
                report = self.run_pre(name)
                self.assertEqual([f.code for f in report.errors(strict=True)], [])
                self.assertEqual(report.exit_code(strict=True), 0)

    def test_label_map_has_one_info_per_labelled_option_or_checkbox(self):
        report = self.run_pre("flat")
        infos = [f for f in report.findings if f.code == "I_LABEL_MAP"]
        self.assertEqual(len(infos), 5)  # other_plan x2, relationship x2, agree
        self.assertEqual({f.level for f in infos}, {"info"})

    def test_label_map_names_the_bound_widget_and_page(self):
        report = self.run_pre("flat")
        by_key = {f.field: dict(f.params) for f in report.findings if f.code == "I_LABEL_MAP"}
        self.assertIn("2.other_plan_no", by_key["other_plan.no"].values())
        self.assertIn(1, by_key["other_plan.no"].values())

    def test_preflight_never_writes(self):
        fx = self.fixture("flat")
        before = {
            n: (fx.root / n).read_bytes() for n in os.listdir(fx.root) if (fx.root / n).is_file()
        }
        self.run_pre(fx=fx)
        after = {
            n: (fx.root / n).read_bytes() for n in os.listdir(fx.root) if (fx.root / n).is_file()
        }
        self.assertEqual(before, after)

    def test_checked_counts_what_was_examined(self):
        self.assertGreater(self.run_pre("flat").checked, 0)

    def test_text_width_uses_helvetica_metrics(self):
        self.assertAlmostEqual(text_width("W", 10), 9.44, places=1)
        self.assertGreater(text_width("WW", 10), text_width("W", 10))
        self.assertAlmostEqual(text_width("00", 20), 2 * text_width("0", 20), places=3)


class TestUnresolved(PreflightCase):
    def test_missing_widget_name(self):
        report = self.run_pre(edit=lambda t: swap(t, "pdf: lastName", "pdf: lastNam"))
        self.assertEqual(self.codes(report, "error"), ["E_UNRESOLVED"])
        self.assertEqual(report.findings[0].field, "member_name")

    def test_ambiguous_short_name(self):
        report = self.run_pre("xfa", edit=lambda t: swap(t, '"Page1[0].f1_14[0]"', '"f1_14[0]"'))
        self.assertEqual(self.codes(report, "error"), ["E_UNRESOLVED"])

    def test_wrong_table_slot_name(self):
        report = self.run_pre(
            "flat", edit=lambda t: swap(t, '"3.item_date.{i}"', '"3.item_date.{n}"')
        )
        self.assertIn("E_UNRESOLVED", self.codes(report, "error"))

    def test_stride_base_that_misses_names(self):
        report = self.run_pre("stride", edit=lambda t: swap(t, "base: 3", "base: 4"))
        self.assertEqual(self.codes(report, "error").count("E_UNRESOLVED"), 3)


class TestKindMismatch(PreflightCase):
    def test_kinds_against_the_wrong_widget_type(self):
        cases = {
            "text on a checkbox": lambda t: swap(
                t,
                '{pdf: "7.agree", kind: checkbox, label: "Agree"}',
                '{pdf: "7.agree", kind: text}',
            ),
            "checkbox on text": lambda t: swap(
                t,
                "pdf: otherPlanName, kind: text, max_len: 25",
                "pdf: otherPlanName, kind: checkbox",
            ),
            "money on checkbox": lambda t: swap(
                t,
                '{pdf: "7.agree", kind: checkbox, label: "Agree"}',
                '{pdf: "7.agree", kind: money}',
            ),
        }
        for label, edit in cases.items():
            with self.subTest(label):
                self.assertIn("E_KIND_MISMATCH", self.codes(self.run_pre(edit=edit), "error"))

    def test_comb_length_must_equal_max_len(self):
        report = self.run_pre(
            edit=lambda t: swap(t, "kind: comb, length: 8", "kind: comb, length: 6")
        )
        self.assertIn("E_KIND_MISMATCH", self.codes(report, "error"))

    def test_comb_needs_the_comb_flag(self):
        report = self.run_pre(
            "comb",
            edit=lambda t: swap(
                t, "{pdf: note, kind: text, max_len: 8}", "{pdf: note, kind: comb, length: 8}"
            ),
        )
        self.assertIn("E_KIND_MISMATCH", self.codes(report, "error"))

    def test_choice_on_a_text_widget(self):
        def edit(text: str) -> str:
            return swap(
                text,
                "pdf: otherPlanName, kind: text, max_len: 25",
                "pdf: otherPlanName, kind: choice, options: {a: {label: A, on: x}}",
            )

        self.assertIn("E_KIND_MISMATCH", self.codes(self.run_pre(edit=edit), "error"))

    def test_option_widgets_must_be_distinct(self):
        report = self.run_pre("option", edit=lambda t: swap(t, "pdf: opt_pickup", "pdf: opt_mail"))
        self.assertTrue({"E_KIND_MISMATCH", "E_LABEL_AMBIGUOUS"} & set(self.codes(report, "error")))

    def test_asserted_on_state_must_exist_on_the_widgets(self):
        report = self.run_pre(edit=lambda t: swap(t, 'on: "Choice1"', 'on: "Bogus"'))
        self.assertIn("E_KIND_MISMATCH", self.codes(report, "error"))

    def test_correct_on_state_is_clean(self):
        self.assertClean(self.run_pre())


class TestOverflow(PreflightCase):
    def test_font_too_large_for_a_narrow_part(self):
        report = self.run_pre(
            edit=lambda t: swap(
                t, "parts: [year, month, day], font: 7", "parts: [year, month, day], font: 30"
            )
        )
        self.assertIn("E_OVERFLOW", self.codes(report, "error"))

    def test_max_len_worst_case_wider_than_the_widget(self):
        report = self.run_pre(
            edit=lambda t: swap(t, "required: true, max_len: 30", "required: true, max_len: 60")
        )
        self.assertIn("E_OVERFLOW", self.codes(report, "error"))

    def test_max_len_that_fits_is_clean(self):
        self.assertNotIn("E_OVERFLOW", self.codes(self.run_pre()))

    def test_money_digits_worst_case(self):
        report = self.run_pre(
            edit=lambda t: swap(
                t,
                'thousands: ",", font: 8, required: true',
                'thousands: ",", font: 8, required: true, max_digits: 20',
            )
        )
        self.assertIn("E_OVERFLOW", self.codes(report, "error"))

    def test_comb_cell_width_worst_case(self):
        report = self.run_pre(
            edit=lambda t: swap(
                t, "kind: comb, length: 8, font: 10", "kind: comb, length: 8, font: 50"
            )
        )
        self.assertIn("E_OVERFLOW", self.codes(report, "error"))

    def test_split_part_worst_case(self):
        report = self.run_pre(
            edit=lambda t: swap(t, "charset: digits, font: 9", "charset: alnum, font: 40")
        )
        self.assertIn("E_OVERFLOW", self.codes(report, "error"))


class TestOverflowFit(PreflightCase):
    def overflow(self, max_len: int, fx: Fixture | None = None):
        report = self.run_pre(
            fx=fx,
            edit=lambda t: swap(
                t, "required: true, max_len: 30", f"required: true, max_len: {max_len}"
            ),
        )
        return [f for f in report.findings if f.code == "E_OVERFLOW"]

    def test_message_names_the_largest_fitting_max_len(self):
        (finding,) = self.overflow(60)
        fit = dict(finding.params)["fit"]
        self.assertIsInstance(fit, int)
        self.assertIn(f"largest max_len that fits: {fit}", finding.message)

    def test_reported_length_is_the_maximum(self):
        (finding,) = self.overflow(60)
        fit = dict(finding.params)["fit"]
        self.assertEqual(self.overflow(fit), [])
        self.assertEqual(len(self.overflow(fit + 1)), 1)

    def test_spec_max_len_above_the_widget_maxlen_overflows(self):
        """Build refuses a value longer than /MaxLen, so preflight must too; fit names the cap."""
        fx = self.fixture("flat")
        self.assertEqual(self.overflow(13, fx), [])
        rewrite_template(fx, cap_text_maxlen("lastName", 12))
        (finding,) = self.overflow(13, fx)
        self.assertEqual(dict(finding.params)["fit"], 12)
        self.assertEqual(self.overflow(12, fx), [])

    def test_message_carries_the_length_never_the_worst_case_value(self):
        (finding,) = self.overflow(60)
        self.assertNotIn("W" * 5, finding.message)
        self.assertNotIn("W", finding.message.replace("worst-case", ""))


class TestWarnings(PreflightCase):
    def test_no_max_len_warns_only_for_unbounded_text(self):
        report = self.run_pre(
            "comb",
            edit=lambda t: swap(
                t, "{pdf: note, kind: text, max_len: 8}", "{pdf: note, kind: text}"
            ),
        )
        self.assertEqual([f.field for f in report.findings if f.code == "W_NO_MAX_LEN"], ["note"])
        self.assertNotIn("W_NO_MAX_LEN", self.codes(self.run_pre("comb")))

    def test_unmapped_widgets_warn_unless_ignored(self):
        def drop_ignore(text: str) -> str:
            return text[: text.index("ignore:")] + text[text.index("rules:") :]

        report = self.run_pre(edit=drop_ignore)
        warned = sorted(f.field for f in report.findings if f.code == "W_UNMAPPED")
        self.assertEqual(warned, ["ClearData", "office_use.note", "signature"])
        self.assertEqual(report.exit_code(), 0)
        self.assertEqual(report.exit_code(strict=True), 1)
        self.assertNotIn("W_UNMAPPED", self.codes(self.run_pre()))

    def test_missing_label_warns_and_strict_fails(self):
        report = self.run_pre(edit=lambda t: swap(t, ', label: "Agree"}', "}"))
        self.assertEqual([f.field for f in report.findings if f.code == "W_NO_LABEL"], ["agree"])
        self.assertEqual((report.exit_code(), report.exit_code(strict=True)), (0, 1))

    def test_xfa_warns_but_is_strict_exempt(self):
        report = self.run_pre("xfa")
        self.assertIn("W_XFA", self.codes(report, "warn"))
        self.assertEqual(report.exit_code(strict=True), 0)
        self.assertNotIn("W_XFA", self.codes(self.run_pre("flat")))


class TestLabels(PreflightCase):
    def test_label_not_present_near_any_candidate(self):
        report = self.run_pre("radio", edit=lambda t: swap(t, 'label: "Cheque"', 'label: "Zzz"'))
        self.assertIn("E_LABEL_NOT_FOUND", self.codes(report, "error"))

    def test_no_option_next_to_not_is_not_found_rather_than_matched(self):
        report = self.run_pre("shared", edit=lambda t: swap(t, "pdf: yn_no", "pdf: third_box"))
        self.assertIn("E_LABEL_NOT_FOUND", self.codes(report, "error"))

    def test_two_options_with_one_label_are_ambiguous(self):
        report = self.run_pre("swapped", edit=lambda t: swap(t, 'label: "No"', 'label: "Yes"'))
        self.assertIn("E_LABEL_AMBIGUOUS", self.codes(report, "error"))

    def test_one_label_nearest_two_widgets_is_ambiguous(self):
        fx = self.fixture("option")
        from tests.forms_tests.fixtures_pdf import build_ambiguous_label_pdf

        pdf = fx.root / "maybe.pdf"
        build_ambiguous_label_pdf(pdf)
        spec = (
            "form: maybe\ntemplate: {path: maybe.pdf, sha256: SHA}\nfields:\n  m:\n    kind: choice\n    options:\n"
            "      a: {label: Maybe, pdf: left_box}\n      b: {label: Maybe, pdf: right_box}\n"
        )
        import hashlib

        text = spec.replace("SHA", hashlib.sha256(pdf.read_bytes()).hexdigest())
        report = preflight(parse_spec(text, source_path=str(fx.root / "maybe.yaml")))
        self.assertIn("E_LABEL_AMBIGUOUS", self.codes(report, "error"))

    def test_swapped_form_binds_by_label_not_on_state_name(self):
        report = self.run_pre("swapped")
        self.assertClean(report)
        self.assertEqual(len([f for f in report.findings if f.code == "I_LABEL_MAP"]), 2)

    def test_asserted_on_that_disagrees_with_the_label_resolved_widget(self):
        report = self.run_pre(
            "swapped",
            edit=lambda t: swap(t, '"yes": {label: "Yes"}', '"yes": {label: "Yes", on: "Yes"}'),
        )
        self.assertIn("E_KIND_MISMATCH", self.codes(report, "error"))

    def test_asserted_on_that_agrees_with_the_label_resolved_widget(self):
        report = self.run_pre(
            "swapped",
            edit=lambda t: swap(t, '"yes": {label: "Yes"}', '"yes": {label: "Yes", on: "No"}'),
        )
        self.assertClean(report)

    def test_single_span_yes_no_resolves_each_label_to_its_own_widget(self):
        report = self.run_pre("shared")
        self.assertClean(report)
        bound = {f.field: dict(f.params) for f in report.findings if f.code == "I_LABEL_MAP"}
        self.assertIn("yn_yes", bound["agree.yes"].values())
        self.assertIn("yn_no", bound["agree.no"].values())

    def test_label_matching_ignores_case_and_punctuation(self):
        report = self.run_pre("radio", edit=lambda t: swap(t, 'label: "Cash"', 'label: "CASH:"'))
        self.assertClean(report)


class TestTemplate(PreflightCase):
    def test_hash_mismatch(self):
        fx = self.fixture("flat")
        text = swap(fx.spec.read_text(encoding="utf-8"), template_sha256("flat"), FAKE_SHA)
        report = preflight(parse_spec(text, source_path=str(fx.spec)))
        self.assertEqual(self.codes(report, "error"), ["E_TEMPLATE_HASH"])

    def test_drift_diff_names_added_removed_and_retyped_widgets(self):
        import pymupdf

        fx = self.fixture("flat")
        with pymupdf.open(str(fx.pdf)) as doc:
            page = doc[0]
            for widget in list(page.widgets()):
                if widget.field_name in ("3.balance", "7.agree"):
                    page.delete_widget(widget)
            for name, kind in (
                ("brand_new", pymupdf.PDF_WIDGET_TYPE_TEXT),
                ("7.agree", pymupdf.PDF_WIDGET_TYPE_TEXT),
            ):
                widget = pymupdf.Widget()
                widget.field_name = name
                widget.field_type = kind  # noqa
                widget.rect = pymupdf.Rect(400, 700, 500, 716)
                page.add_widget(widget)
            doc.saveIncr()
        report = preflight(
            parse_spec(fx.spec.read_text(encoding="utf-8"), source_path=str(fx.spec))
        )
        drift = [f for f in report.findings if f.code == "E_TEMPLATE_HASH"]
        self.assertTrue(drift)
        text = " ".join(
            [f.field + " " + f.message + " " + " ".join(str(v) for _, v in f.params) for f in drift]
        )
        for name in ("3.balance", "brand_new", "7.agree"):
            self.assertIn(name, text, f"{name} missing from drift diff")

    def test_missing_template(self):
        fx = self.fixture("flat")
        os.remove(fx.pdf)
        report = preflight(
            parse_spec(fx.spec.read_text(encoding="utf-8"), source_path=str(fx.spec))
        )
        self.assertEqual(self.codes(report, "error"), ["E_TEMPLATE"])

    def test_unreadable_template(self):
        fx = self.fixture("flat")
        fx.pdf.write_bytes(b"not a pdf")
        report = preflight(
            parse_spec(fx.spec.read_text(encoding="utf-8"), source_path=str(fx.spec))
        )
        self.assertIn("E_TEMPLATE", self.codes(report, "error"))

    def test_zero_widget_template_says_so_and_points_at_inject(self):
        report = self.run_pre("zero")
        found = [f for f in report.findings if f.code == "E_NO_WIDGETS"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].level, "error")
        self.assertIn("0 AcroForm widgets", found[0].message)
        self.assertIn("inject:", found[0].message)
        self.assertEqual(report.exit_code(), 1)

    def overlay_report(self, template: bytes) -> Report:
        fx = ov.write_overlay_fixture(os.path.join(self.tmpdir, "o"), template=template)
        return preflight(parse_spec(fx.spec.read_text(encoding="utf-8"), source_path=str(fx.spec)))

    def test_overlay_template_with_xfa_is_rejected(self):
        with pymupdf.open(stream=ov.build_template(), filetype="pdf") as doc:
            doc.xref_set_key(doc.pdf_catalog(), "AcroForm/XFA", "[]")
            template = doc.tobytes()
        report = self.overlay_report(template)
        self.assertEqual(self.codes(report, "error"), ["E_INJECT_TARGET"])
        self.assertEqual(dict(report.findings[0].params), {"reason": "xfa"})
        self.assertEqual(report.findings[0].message, "inject target invalid: xfa")
        self.assertEqual(report.exit_code(), 1)

    def test_overlay_template_without_xfa_is_clean(self):
        self.assertEqual(self.codes(self.overlay_report(ov.build_template())), [])

    def test_template_path_override(self):
        fx = self.fixture("flat")
        spec = parse_spec(fx.spec.read_text(encoding="utf-8"), source_path=str(fx.spec))
        other = write_fixture(os.path.join(self.tmpdir, "elsewhere"), "flat")
        self.assertClean(preflight(spec, template_path=str(other.pdf)))


class TestPreflightCli(PreflightCase):
    def test_clean_spec_exit_zero_and_summary_line(self):
        fx = self.fixture("flat")
        result = run_forms("preflight", str(fx.spec))
        self.assertEqual(result.rc, 0)
        self.assertEqual(result.out.splitlines()[-1], "forms preflight: 0 error, 0 warn")

    def test_strict_turns_warnings_into_failure_but_not_info_or_xfa(self):
        flat = self.fixture("flat")
        text = flat.spec.read_text(encoding="utf-8")
        flat.spec.write_text(
            text[: text.index("ignore:")] + text[text.index("rules:") :], encoding="utf-8"
        )
        self.assertEqual(run_forms("preflight", str(flat.spec)).rc, 0)
        self.assertEqual(run_forms("preflight", str(flat.spec), "--strict").rc, 1)
        self.assertEqual(run_forms("preflight", str(self.fixture("xfa").spec), "--strict").rc, 0)

    def test_json_report_lists_findings(self):
        fx = self.fixture("zero")
        result = run_forms("preflight", str(fx.spec), "--format", "json")
        self.assertEqual(result.rc, 1)
        self.assertIn("E_NO_WIDGETS", result.codes())
        self.assertIs(result.json()["ok"], False)


if __name__ == "__main__":
    unittest.main()
