"""Validator teeth: inject ONE defect at a time into a throwaway copy of a good build.

Each case asserts three things so the test cannot pass for the wrong reason:
the good pair still validates clean, the copy with ONE defect is caught with the
expected code, and the code is absent from the good pair's findings.

Teeth-probe: to prove a case goes red, neuter the named check in
``forms.readback.validate_post`` (or ``forms.rules.validate_pre`` for the PRE
cases) and re-run only this module with ``make test TESTS=tests.forms_tests.test_validator_teeth``
(delete ``__pycache__`` between mutations).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import pymupdf

from tests.forms_tests.fixtures_build import dump_fill, fill_data, make_attachment
from tests.forms_tests.fixtures_case import FormsCase, run_forms
from tests.forms_tests.fixtures_read import mutated_copy, page_hashes, read_widgets, widget_xref


class TeethCase(FormsCase):
    image_attachments = False

    def setUp(self) -> None:
        super().setUp()
        self.fx = self.fixture("flat", image_attachments=self.image_attachments)
        built = self.build(self.fx)
        self.assertEqual(built.rc, 0, built.out)
        good = self.post(self.fx)
        self.assertEqual(
            (good.rc, good.findings()), (0, []), "the good build must validate with zero findings"
        )

    def inject(self, mutate, *, rewrite: bool = False) -> Path:
        return mutated_copy(self.fx.out(), self.fx.root / "defect.pdf", mutate, rewrite=rewrite)

    def caught(self, defect: Path, code: str):
        """Assert ``code`` fires on the defective copy and that the good pair is still clean."""
        result = self.post(self.fx, defect)
        self.assertEqual(result.rc, 1, f"{code} not caught: {result.out}")
        self.assertIn(code, result.codes())
        good = self.post(self.fx)
        self.assertEqual(good.rc, 0)
        self.assertNotIn(code, good.codes())
        return result

    def xref(self, name: str) -> int:
        return widget_xref(self.fx.out(), name)


class TestPdfDefects(TeethCase):
    def test_stale_value_left_in_an_unused_slot(self):
        """Neuter: the unused-slot emptiness check (E_STALE_VALUE) in validate_post."""
        xref = self.xref("3.item_date.2")
        result = self.caught(
            self.inject(lambda d: d.xref_set_key(xref, "V", "(2025-05-05)")), "E_STALE_VALUE"
        )
        self.assertNotIn("2025-05-05", result.out)

    def test_stale_value_in_the_unused_amount_cell_too(self):
        xref = self.xref("3.total_claimed.2")
        self.caught(self.inject(lambda d: d.xref_set_key(xref, "V", "(1.00)")), "E_STALE_VALUE")

    def test_stale_value_in_a_widget_the_spec_neither_maps_nor_ignores(self):
        """Neuter: the unmapped-widget emptiness loop (E_STALE_VALUE) in readback._check_widgets.

        A different path from the unused-slot cases above: those widgets are planned clear-writes,
        this one is not planned at all. Dropping ``signature`` from ``ignore:`` leaves it unmapped.
        """
        text = self.fx.spec.read_text(encoding="utf-8")
        loose = text.replace("  - signature\n", "")
        self.assertNotEqual(loose, text)
        alt = self.fx.root / "unmapped.yaml"
        alt.write_text(loose, encoding="utf-8")
        xref = self.xref("signature")
        defect = self.inject(lambda d: d.xref_set_key(xref, "V", "(someone)"))

        def validate(pdf: Path):
            return run_forms(
                "validate", str(self.fx.fill), str(pdf), "--spec", str(alt), "--format", "json"
            )

        result = validate(defect)
        self.assertEqual(result.rc, 1, result.out)
        self.assertEqual([f["field"] for f in result.find("E_STALE_VALUE")], ["signature"])
        self.assertNotIn("someone", result.out)
        good = validate(self.fx.out())  # same spec, empty widget: only the defect differs
        self.assertEqual(good.rc, 0, good.out)
        self.assertNotIn("E_STALE_VALUE", good.codes())

    def test_value_cut_short_in_the_pdf(self):
        """Neuter: the read-back equality check (E_READBACK) in validate_post."""
        xref = self.xref("lastName")
        self.caught(self.inject(lambda d: d.xref_set_key(xref, "V", "(Testper)")), "E_READBACK")

    def test_value_that_cannot_fit_its_box(self):
        """Neuter: the fit check (E_TRUNCATED) in validate_post.

        POST measures the formatted value at the spec font against the template box, so the
        defect is a spec font that is too large for the box (the build's own gate would refuse it).
        """
        text = self.fx.spec.read_text(encoding="utf-8")
        big = text.replace(
            "parts: [year, month, day], font: 7", "parts: [year, month, day], font: 40"
        )
        self.assertNotEqual(big, text)
        alt = self.fx.root / "big-font.yaml"
        alt.write_text(big, encoding="utf-8")
        result = run_forms(
            "validate",
            str(self.fx.fill),
            str(self.fx.out()),
            "--spec",
            str(alt),
            "--format",
            "json",
        )
        self.assertEqual(result.rc, 1, result.out)
        self.assertIn("E_TRUNCATED", result.codes())
        self.assertNotIn("E_TRUNCATED", self.post(self.fx).codes())

    def test_wrong_checkbox_state_swapped_choice(self):
        """Neuter: the ticked-widget identity check (E_CHECKBOX_STATE) in validate_post."""
        yes_box, no_box = self.xref("2.other_plan_yes"), self.xref("2.other_plan_no")

        def swap(doc):
            doc.xref_set_key(yes_box, "AS", "/Yes")
            doc.xref_set_key(no_box, "AS", "/Off")

        self.caught(self.inject(swap), "E_CHECKBOX_STATE")

    def test_wrong_checkbox_state_unticked(self):
        box = self.xref("7.agree")
        self.caught(self.inject(lambda d: d.xref_set_key(box, "AS", "/Off")), "E_CHECKBOX_STATE")

    def test_wrong_checkbox_state_unknown_state_name(self):
        box = self.xref("7.agree")
        self.caught(self.inject(lambda d: d.xref_set_key(box, "AS", "/Bogus")), "E_CHECKBOX_STATE")

    def test_sibling_left_ticked_in_a_radio_group(self):
        group = [w.xref for w in read_widgets(self.fx.out()) if w.name == "2.relationship"]
        self.caught(
            self.inject(lambda d: d.xref_set_key(group[1], "AS", "/Choice2")), "E_CHECKBOX_STATE"
        )

    def test_attachment_pages_reordered(self):
        """Neuter: the positional page-hash comparison (E_ATTACHMENT_ORDER) in validate_post."""
        self.caught(self.inject(lambda d: d.move_page(2, 1), rewrite=True), "E_ATTACHMENT_ORDER")

    def test_attachment_page_replaced_by_a_different_document(self):
        other = make_attachment(self.fx.root / "other.pdf", tag="zzz")

        def substitute(doc):
            doc.delete_page(2)
            with pymupdf.open(str(other)) as src:
                doc.insert_pdf(src, from_page=0, to_page=0, start_at=2)

        self.caught(self.inject(substitute, rewrite=True), "E_ATTACHMENT_ORDER")


class TestImageOnlyAttachments(TeethCase):
    """Two image-only scans of identical size share a content stream; only their XObjects differ."""

    image_attachments = True

    def test_the_fixture_really_is_content_stream_identical(self):
        hashes = page_hashes(self.fx.out())
        self.assertEqual(hashes[1], hashes[2])

    def test_two_distinct_image_attachments_swapped(self):
        """Neuter: XObject hashing in attachments.page_hash (content-stream-only hashing passes this)."""
        self.caught(self.inject(lambda d: d.move_page(2, 1), rewrite=True), "E_ATTACHMENT_ORDER")

    def test_one_image_page_substituted_for_another_of_the_same_size(self):
        other = make_attachment(self.fx.root / "scan-z.pdf", tag="zzz", image=True)

        def substitute(doc):
            doc.delete_page(2)
            with pymupdf.open(str(other)) as src:
                doc.insert_pdf(src, from_page=0, to_page=0, start_at=2)

        self.caught(self.inject(substitute, rewrite=True), "E_ATTACHMENT_ORDER")

    def test_image_file_replaced_on_disk_after_the_build(self):
        make_attachment(self.fx.attachments[1], tag="zzz", image=True)
        result = self.post(self.fx)
        self.assertEqual(result.rc, 1, result.out)
        self.assertEqual({f["code"] for f in result.findings()}, {"E_ATTACHMENT_ORDER"})
        self.assertEqual(
            {f["field"] for f in result.find("E_ATTACHMENT_ORDER")}, {"attachments[2]"}
        )


class TestFillDefects(TeethCase):
    def alt_fill(self, **overrides) -> Path:
        path = self.fx.root / "alt.fill.yaml"
        path.write_text(dump_fill(fill_data("flat", **overrides)), encoding="utf-8")
        return path

    def run_alt(self, path: Path, *extra: str):
        return run_forms(
            "validate",
            str(path),
            str(self.fx.out()),
            "--spec",
            str(self.fx.spec),
            "--format",
            "json",
            *extra,
        )

    def test_missing_required_field_is_a_pre_error(self):
        """Neuter: the required check in validate_pre."""
        result = self.run_alt(self.alt_fill(member_name=None))
        self.assertEqual(result.rc, 1)
        found = result.find("E_MISSING_REQUIRED")
        self.assertEqual([(f["field"], f["level"]) for f in found], [("member_name", "error")])
        self.assertEqual(self.post(self.fx).rc, 0)

    def test_unknown_fill_key_is_a_warning_and_an_error_under_strict(self):
        """Neuter: the unknown-key scan (W_UNKNOWN_KEY) in validate_pre."""
        path = self.alt_fill(membr_name="typo")
        loose = self.run_alt(path)
        self.assertEqual(loose.rc, 0, loose.out)
        self.assertEqual([f["level"] for f in loose.find("W_UNKNOWN_KEY")], ["warn"])
        strict = self.run_alt(path, "--strict")
        self.assertEqual(strict.rc, 1)
        self.assertIn("W_UNKNOWN_KEY", strict.codes())
        self.assertEqual(self.post(self.fx, None, "--strict").rc, 0)


if __name__ == "__main__":
    unittest.main()
