"""build.py / `forms build`: successful builds, templates, promotion and sidecar."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

import pymupdf

from core.fileutil import file_sha256
from tests.forms_tests.fixtures_build import Fixture, make_attachment
from tests.forms_tests.fixtures_build_cases import BuildCase
from tests.forms_tests.fixtures_case import patch_used, run_forms
from tests.forms_tests.fixtures_defs import EXPECTED_FLAT_TEXT, FLAT_UNUSED_SLOT_FIELDS
from tests.forms_tests.fixtures_read import (
    mutated_copy,
    read_widgets,
    rewrite_template,
    text_values,
    widget_near_word,
    widget_xref,
)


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
