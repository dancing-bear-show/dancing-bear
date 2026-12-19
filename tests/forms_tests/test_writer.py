"""writer.py (B.1): raw /V /DA /AP written by xref, no widget.update(), AcroForm flags."""

from __future__ import annotations

import re
import unittest

import pymupdf

from forms.fillfile import FillFile
from forms.inspect import list_fields
from forms.writer import WriteOp, _raw, apply_ops, prepare_acroform
from tests.forms_tests.fixtures_case import FormsCase
from tests.forms_tests.fixtures_read import read_widgets, text_values, widget_xref


def raw_da(doc, xref: int) -> str:
    match = re.search(r"/DA\s*\((.*?)\)\s*(?:/|>>|$)", doc.xref_object(xref), re.S)
    if not match:
        raise AssertionError(f"no parenthesised /DA on xref {xref}")
    return match.group(1)


class TestApplyOps(FormsCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx = self.fixture("flat")
        self.xref = widget_xref(self.fx.pdf, "3.total_claimed.5")

    def saved(self, ops: list[WriteOp]) -> pymupdf.Document:
        doc = pymupdf.open(str(self.fx.pdf))
        # fetch live widgets first: a writer that calls widget.update() on them would clobber its own writes
        _ = [w for i in range(doc.page_count) for w in doc[i].widgets()]
        self.assertEqual(apply_ops(doc, ops), len(ops))
        out = self.fx.root / "written.pdf"
        doc.save(str(out), garbage=0)
        doc.close()
        return pymupdf.open(str(out))

    def test_text_op_writes_parenthesised_da_with_the_spec_size_and_the_value(self):
        doc = self.saved([WriteOp(self.xref, "text", text="1,200.50", font=8)])
        da = raw_da(doc, self.xref)
        self.assertRegex(da, r"\b8(\.0+)? Tf")
        self.assertIn("/V (1,200.50)", re.sub(r"\s+", " ", doc.xref_object(self.xref)))

    def test_two_sizes_do_not_bleed_into_each_other(self):
        other = widget_xref(self.fx.pdf, "4.DOB.year")
        doc = self.saved(
            [
                WriteOp(self.xref, "text", text="1", font=8),
                WriteOp(other, "text", text="1990", font=7),
            ]
        )
        self.assertRegex(raw_da(doc, self.xref), r"\b8(\.0+)? Tf")
        self.assertRegex(raw_da(doc, other), r"\b7(\.0+)? Tf")

    def test_appearance_is_nulled_so_viewers_regenerate_it(self):
        doc = self.saved([WriteOp(self.xref, "text", text="x", font=8)])
        self.assertEqual(doc.xref_get_key(self.xref, "AP")[0], "null")

    def test_special_characters_survive_a_save_and_reopen(self):
        values = {
            "lastName": r"Lee (Jr) a\b",
            "otherPlanName": "Lee (Jr",
            "3.balance": "Jr) Lee",
            "3.plan_paid": r"C:\dir\\file",
        }
        ops = [
            WriteOp(widget_xref(self.fx.pdf, name), "text", text=value, font=9)
            for name, value in values.items()
        ]
        doc = self.saved(ops)
        doc.close()
        read = text_values(self.fx.root / "written.pdf")
        for name, value in values.items():
            self.assertEqual(read[name], value, name)

    def test_empty_text_clears_a_prefilled_value(self):
        with pymupdf.open(str(self.fx.pdf)) as doc:
            doc.xref_set_key(self.xref, "V", "(stale)")
            doc.saveIncr()
        doc = self.saved([WriteOp(self.xref, "text", text="", font=8)])
        doc.close()
        self.assertEqual(text_values(self.fx.root / "written.pdf")["3.total_claimed.5"], "")

    def test_checkbox_state_and_off(self):
        agree = widget_xref(self.fx.pdf, "7.agree")
        doc = self.saved([WriteOp(agree, "checkbox", state="Yes")])
        self.assertEqual(doc.xref_get_key(agree, "AS"), ("name", "/Yes"))
        doc.close()
        doc = self.saved([WriteOp(agree, "checkbox", state=None)])
        self.assertEqual(doc.xref_get_key(agree, "AS"), ("name", "/Off"))

    def test_ops_apply_by_xref_not_by_name(self):
        group = [w.xref for w in read_widgets(self.fx.pdf) if w.name == "2.relationship"]
        doc = self.saved([WriteOp(group[1], "checkbox", state="Choice2")])
        self.assertEqual(doc.xref_get_key(group[1], "AS"), ("name", "/Choice2"))
        self.assertEqual(doc.xref_get_key(group[0], "AS"), ("name", "/Off"))

    def test_returns_the_number_of_widgets_written(self):
        doc = pymupdf.open(str(self.fx.pdf))
        self.assertEqual(apply_ops(doc, []), 0)
        self.assertEqual(apply_ops(doc, [WriteOp(self.xref, "text", text="a", font=8)]), 1)


class TestRawRowLookup(unittest.TestCase):
    def fill(self) -> FillFile:
        rows: list[dict[str, object]] = [{"amount": "first"}, {"amount": "second"}]
        return FillFile("f", {}, {"items": rows}, [], [], ".", "fill.yaml")

    def test_rows_are_one_based(self):
        self.assertEqual(_raw(self.fill(), "items", 1, "amount"), "first")
        self.assertEqual(_raw(self.fill(), "items", 2, "amount"), "second")
        self.assertIsNone(_raw(self.fill(), "items", 3, "amount"))

    def test_a_row_below_one_is_refused_not_read_from_the_end(self):
        """Neuter: the `row < 1` guard in writer._raw (row 0 would read the LAST row)."""
        for row in (0, -1):
            with self.subTest(row=row), self.assertRaises(ValueError) as caught:
                _raw(self.fill(), "items", row, "amount")
            self.assertNotIn("second", str(caught.exception))
            self.assertIn("items", str(caught.exception))


class TestPrepareAcroform(FormsCase):
    def need_appearances(self, doc) -> tuple[str, str]:
        return doc.xref_get_key(-1, "Root/AcroForm/NeedAppearances")

    def test_sets_need_appearances_true(self):
        doc = pymupdf.open(str(self.fixture("flat").pdf))
        self.assertEqual(self.need_appearances(doc), ("bool", "false"))
        self.assertFalse(prepare_acroform(doc))
        self.assertEqual(self.need_appearances(doc), ("bool", "true"))

    def test_removes_xfa_and_reports_it(self):
        doc = pymupdf.open(str(self.fixture("xfa").pdf))
        self.assertNotEqual(doc.xref_get_key(-1, "Root/AcroForm/XFA")[0], "null")
        self.assertTrue(prepare_acroform(doc))
        self.assertEqual(doc.xref_get_key(-1, "Root/AcroForm/XFA")[0], "null")
        self.assertEqual(self.need_appearances(doc), ("bool", "true"))

    def test_second_call_finds_no_xfa(self):
        doc = pymupdf.open(str(self.fixture("xfa").pdf))
        prepare_acroform(doc)
        self.assertFalse(prepare_acroform(doc))


class TestBuiltOutputRawKeys(FormsCase):
    """B.1 end to end: build, reopen, read the raw keys."""

    def test_output_keeps_fields_filled_with_parenthesised_da_and_null_ap(self):
        fx = self.fixture("flat", member_name=r"Lee (Jr) a\b")
        self.assertEqual(self.build(fx).rc, 0)
        doc = pymupdf.open(str(fx.out()))
        sizes = {"lastName": 9, "3.total_claimed.5": 8, "4.DOB.year": 7}
        for name, size in sizes.items():
            xref = widget_xref(fx.out(), name)
            self.assertRegex(raw_da(doc, xref), rf"\b{size}(\.0+)? Tf", name)
            self.assertEqual(doc.xref_get_key(xref, "AP")[0], "null", name)
        self.assertEqual(text_values(fx.out())["lastName"], r"Lee (Jr) a\b")

    def test_output_acroform_needs_appearances_and_has_no_xfa(self):
        fx = self.fixture("xfa")
        self.assertEqual(self.build(fx).rc, 0)
        doc = pymupdf.open(str(fx.out()))
        self.assertEqual(doc.xref_get_key(-1, "Root/AcroForm/NeedAppearances"), ("bool", "true"))
        self.assertEqual(doc.xref_get_key(-1, "Root/AcroForm/XFA")[0], "null")
        self.assertEqual(len(list_fields(fx.out())), 3)

    def test_the_template_itself_is_not_modified(self):
        fx = self.fixture("flat")
        before = fx.pdf.read_bytes()
        self.assertEqual(self.build(fx).rc, 0)
        self.assertEqual(fx.pdf.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
