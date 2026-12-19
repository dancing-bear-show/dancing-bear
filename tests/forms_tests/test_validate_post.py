"""validate POST (fill <-> generated PDF): each POST code, with a passing twin."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import pymupdf

from forms.inspect import list_fields
from tests.forms_tests.fixtures_build import dump_fill, fill_data, make_attachment
from tests.forms_tests.fixtures_case import FormsCase
from tests.forms_tests.fixtures_read import mutated_copy, widget_xref


class PostCase(FormsCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx = self.fixture("flat")
        self.assertEqual(self.build(self.fx).rc, 0)

    def variant(self, mutate, *, rewrite: bool = False, name: str = "variant.pdf") -> Path:
        return mutated_copy(self.fx.out(), self.fx.root / name, mutate, rewrite=rewrite)

    def xref(self, name: str) -> int:
        return widget_xref(self.fx.out(), name)


class TestGoodPair(PostCase):
    def test_a_fresh_build_validates_with_no_findings(self):
        result = self.post(self.fx)
        self.assertEqual(result.rc, 0, result.out)
        self.assertEqual(result.findings(), [])

    def test_strict_also_passes(self):
        self.assertEqual(self.post(self.fx, None, "--strict").rc, 0)

    def test_every_other_fixture_validates_after_building(self):
        for name in ("xfa", "comb", "radio", "swapped", "stride", "option", "shared"):
            with self.subTest(name=name):
                fx = self.fixture(name)
                self.assertEqual(self.build(fx).rc, 0)
                result = self.post(fx)
                self.assertEqual(result.rc, 0, result.out)
                self.assertEqual([f for f in result.findings() if f["level"] != "info"], [])


class TestOnStatesComeFromTheBlankTemplate(PostCase):
    def test_template_widgets_expose_on_states_but_the_output_does_not(self):
        template = [i for i in list_fields(self.fx.pdf) if i.type in ("checkbox", "radio")]
        self.assertTrue(template)
        self.assertTrue(
            all(i.on_states for i in template), "template button widgets must expose on-states"
        )
        built = [i for i in list_fields(self.fx.out()) if i.type in ("checkbox", "radio")]
        self.assertEqual(len(built), len(template))
        self.assertTrue(
            all(not i.on_states for i in built), "output buttons have /AP null, so no on-states"
        )

    def test_pdf_alone_cannot_validate_states_so_template_data_is_what_catches_a_bad_one(self):
        agree = self.xref("7.agree")
        bad = self.variant(lambda doc: doc.xref_set_key(agree, "AS", "/NotAState"))
        self.assertIn("E_CHECKBOX_STATE", self.post(self.fx, bad).codes())
        self.assertEqual(self.post(self.fx).rc, 0)


class TestXrefDrift(PostCase):
    def test_a_renamed_widget_at_a_template_xref_is_drift(self):
        parent = self.fx_parent("lastName")

        def rename(doc):
            doc.xref_set_key(parent, "T", "(renamedField)")

        result = self.post(self.fx, self.variant(rename))
        self.assertEqual(result.rc, 1)
        self.assertIn("E_XREF_DRIFT", result.codes())

    def fx_parent(self, name: str) -> int:
        with pymupdf.open(str(self.fx.out())) as doc:
            ref = doc.xref_get_key(self.xref(name), "Parent")[1]
        return int(ref.split()[0])

    def test_unchanged_output_has_no_drift(self):
        self.assertNotIn("E_XREF_DRIFT", self.post(self.fx).codes())


class TestReadback(PostCase):
    def test_changed_value_is_a_readback_error_naming_the_field(self):
        xref = self.xref("lastName")
        bad = self.variant(lambda doc: doc.xref_set_key(xref, "V", "(Someone Else)"))
        result = self.post(self.fx, bad)
        self.assertEqual(result.rc, 1)
        self.assertIn("member_name", [f["field"] for f in result.find("E_READBACK")])
        self.assertNotIn("Someone", result.out)

    def test_fill_changed_after_the_build_no_longer_matches_the_output(self):
        self.fx.fill.write_text(
            dump_fill(fill_data("flat", member_name="Changed After")), encoding="utf-8"
        )
        result = self.post(self.fx)
        self.assertIn("E_READBACK", result.codes())

    def test_unplannable_fill_value_is_a_readback_error_with_no_placeholder_params(self):
        from forms.fillfile import load_fill
        from forms.readback import validate_post
        from forms.spec import load_spec

        self.fx.fill.write_text(
            dump_fill(fill_data("flat", signed_on="2026-02-30")), encoding="utf-8"
        )
        report = validate_post(load_spec(self.fx.spec), load_fill(self.fx.fill), str(self.fx.out()))
        found = [f for f in report.findings if f.code == "E_READBACK" and f.field == "signed_on"]
        self.assertEqual([f.params for f in found], [()])

    def test_only_the_changed_field_is_reported(self):
        xref = self.xref("3.plan_paid")
        bad = self.variant(lambda doc: doc.xref_set_key(xref, "V", "(999.99)"))
        self.assertEqual(
            [f["field"] for f in self.post(self.fx, bad).find("E_READBACK")], ["plan_paid"]
        )


class TestStaleValues(PostCase):
    def test_value_in_an_unmapped_non_ignored_field_is_stale(self):
        text = self.fx.spec.read_text(encoding="utf-8").replace("  - signature\n", "")
        self.fx.spec.write_text(text, encoding="utf-8")
        xref = self.xref("signature")
        bad = self.variant(lambda doc: doc.xref_set_key(xref, "V", "(someone)"))
        self.assertIn("E_STALE_VALUE", self.post(self.fx, bad).codes())

    def test_the_same_value_in_an_ignored_field_is_allowed(self):
        xref = self.xref("signature")
        ok = self.variant(lambda doc: doc.xref_set_key(xref, "V", "(someone)"))
        self.assertNotIn("E_STALE_VALUE", self.post(self.fx, ok).codes())


class TestSidecarChecks(PostCase):
    def sidecar(self) -> Path:
        return Path(f"{self.fx.out()}.forms.json")

    def test_hash_of_a_different_pdf_is_a_mismatched_pair(self):
        data = json.loads(self.sidecar().read_text(encoding="utf-8"))
        data["pdf_sha256"] = "f" * 64
        self.sidecar().write_text(json.dumps(data), encoding="utf-8")
        result = self.post(self.fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_SIDECAR", result.codes())

    def test_pdf_edited_without_refreshing_the_sidecar_is_a_mismatched_pair(self):
        with pymupdf.open(str(self.fx.out())) as doc:
            doc.xref_set_key(self.xref("lastName"), "V", "(Edited)")
            doc.saveIncr()
        self.assertIn("E_SIDECAR", self.post(self.fx).codes())

    def test_missing_sidecar(self):
        self.sidecar().unlink()
        result = self.post(self.fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_SIDECAR", result.codes())

    def test_unparseable_sidecar(self):
        self.sidecar().write_text("{ not json", encoding="utf-8")
        self.assertIn("E_SIDECAR", self.post(self.fx).codes())

    def test_spec_template_hash_must_equal_the_sidecars(self):
        text = self.fx.spec.read_text(encoding="utf-8")
        from tests.forms_tests.fixtures_build import template_sha256

        self.fx.spec.write_text(text.replace(template_sha256("flat"), "b" * 64), encoding="utf-8")
        self.assertIn("E_TEMPLATE_HASH", self.post(self.fx).codes())


class TestPagesAndAttachments(PostCase):
    def test_extra_page_is_a_page_count_error(self):
        result = self.post(self.fx, self.variant(lambda doc: doc.new_page(), rewrite=True))
        self.assertIn("E_PAGE_COUNT", result.codes())

    def test_missing_page_is_a_page_count_error(self):
        result = self.post(self.fx, self.variant(lambda doc: doc.delete_page(2), rewrite=True))
        self.assertIn("E_PAGE_COUNT", result.codes())

    def test_attachment_file_replaced_after_the_build_is_caught_from_the_file_not_the_sidecar(self):
        make_attachment(self.fx.attachments[0], tag="substitute")
        result = self.post(self.fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_ATTACHMENT_ORDER", result.codes())

    def test_findings_name_attachments_by_index(self):
        make_attachment(self.fx.attachments[1], tag="substitute")
        fields = [f["field"] for f in self.post(self.fx).find("E_ATTACHMENT_ORDER")]
        self.assertTrue(fields)
        for field in fields:
            self.assertNotIn("receipt", field)

    def test_pages_in_the_right_order_pass(self):
        self.assertNotIn("E_ATTACHMENT_ORDER", self.post(self.fx).codes())


class TestPostNeedsTheTemplate(PostCase):
    def test_missing_blank_template_is_reported_not_a_traceback(self):
        self.fx.pdf.unlink()
        result = self.post(self.fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_TEMPLATE", result.codes())


if __name__ == "__main__":
    unittest.main()
