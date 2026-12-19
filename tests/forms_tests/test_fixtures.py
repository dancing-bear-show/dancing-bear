"""The synthetic fixtures themselves: they must have the shapes the other tests rely on.

These need only PyMuPDF and PyYAML, so they also guard the fixture generator on its own.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import unittest
from pathlib import Path

import pymupdf
import yaml

from tests.forms_tests import fixtures_build as fxb
from tests.forms_tests import fixtures_case as fxc
from tests.forms_tests import fixtures_defs as fxd
from tests.forms_tests import fixtures_read as fxr


def fields(path: Path) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    with pymupdf.open(str(path)) as doc:
        for page in doc:
            for widget in page.widgets() or []:
                out.setdefault(widget.field_name, []).append(widget.field_type_string)
    return out


class TestBuilders(fxc.FormsCase):
    def make(self, builder, name: str) -> Path:
        path = Path(self.tmpdir) / name
        builder(path)
        return path

    def test_flat_form_uses_dotted_flat_names(self):
        names = fields(self.make(fxb.build_flat_form, "flat.pdf"))
        for name in (
            "3.total_claimed.2",
            "4.DOB.year",
            "3.total_claimed.5",
            "6.refund.cents",
            "certNumber",
        ):
            self.assertIn(name, names)

    def test_xfa_form_has_short_name_collision_and_an_xfa_entry(self):
        path = self.make(fxb.build_xfa_form, "xfa.pdf")
        names = [n for n in fields(path) if n.endswith("f1_14[0]")]
        self.assertEqual(len(names), 2)
        with pymupdf.open(str(path)) as doc:
            self.assertEqual(doc.page_count, 2)
            self.assertNotEqual(doc.xref_get_key(-1, "Root/AcroForm/XFA")[0], "null")

    def test_comb_form_has_a_comb_field_of_eight_cells(self):
        path = self.make(fxb.build_comb_form, "comb.pdf")
        with pymupdf.open(str(path)) as doc:
            widget = next(w for w in doc[0].widgets() if w.field_name == "member_id")
            self.assertEqual(widget.text_maxlen, 8)
            self.assertTrue(widget.field_flags & pymupdf.PDF_TX_FIELD_IS_COMB)

    def test_radio_form_has_one_group_of_three(self):
        names = fields(self.make(fxb.build_radio_form, "radio.pdf"))
        self.assertEqual(names["pay_method"], ["RadioButton"] * 3)

    def test_swapped_form_puts_each_on_state_beside_the_opposite_label(self):
        path = self.make(fxb.build_swapped_checkbox_form, "swapped.pdf")
        with pymupdf.open(str(path)) as doc:
            states = {
                w.rect.y0: set(doc.xref_get_key(w.xref, "AP/N")[1].replace("/", " ").split())
                for w in doc[0].widgets()
            }
        beside_no, beside_yes = (
            fxr.widget_near_word(path, "No"),
            fxr.widget_near_word(path, "Yes"),
        )
        self.assertIn("Yes", states[beside_no.rect[1]])
        self.assertIn("No", states[beside_yes.rect[1]])

    def test_stride_form_names_follow_base_plus_eight_i_zero_padded(self):
        names = fields(self.make(fxb.build_stride_form, "stride.pdf"))
        self.assertEqual(
            [n for n in names if n.startswith("f1_")], [f"f1_{3 + 8 * i:02d}[0]" for i in range(3)]
        )

    def test_zero_widget_pdf_has_no_widgets(self):
        self.assertEqual(fields(self.make(fxb.build_zero_widget_pdf, "zero.pdf")), {})

    def test_option_form_has_separately_named_checkboxes(self):
        names = fields(self.make(fxb.build_option_pdf_form, "option.pdf"))
        self.assertEqual(
            names,
            {"opt_mail": ["CheckBox"], "opt_pickup": ["CheckBox"], "opt_courier": ["CheckBox"]},
        )

    def test_shared_span_form_holds_both_labels_in_one_span_and_each_box_nearest_its_own(self):
        path = self.make(fxb.build_shared_label_span_form, "shared.pdf")
        with pymupdf.open(str(path)) as doc:
            spans = [
                s["text"]
                for b in doc[0].get_text("dict")["blocks"]
                for ln in b.get("lines", [])
                for s in ln["spans"]
            ]
        both = [s for s in spans if "Yes" in s and "No" in s]
        self.assertGreaterEqual(len(both), 1, spans)
        self.assertIn("Not", [s.strip() for s in spans])
        self.assertEqual(fxr.widget_near_word(path, "Yes").name, "yn_yes")
        self.assertEqual(fxr.widget_near_word(path, "No").name, "yn_no")
        self.assertEqual(fxr.widget_near_word(path, "Not").name, "third_box")

    def test_builders_write_the_bytes_the_spec_hash_names(self):
        for name, builder in (
            ("flat", fxb.build_flat_form),
            ("xfa", fxb.build_xfa_form),
            ("zero", fxb.build_zero_widget_pdf),
        ):
            with self.subTest(name=name):
                path = self.make(builder, f"{name}.pdf")
                spec = yaml.safe_load(fxb.make_spec(name))
                self.assertEqual(
                    spec["template"]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest()
                )


class TestSpecsAndFills(fxc.FormsCase):
    def test_every_spec_is_yaml_with_the_matching_form_and_template_name(self):
        for name in fxd.FIXTURE_NAMES:
            with self.subTest(name=name):
                spec = yaml.safe_load(fxb.make_spec(name))
                self.assertEqual(spec["form"], fxd.FIXTURES[name].form)
                self.assertEqual(spec["template"]["path"], fxb.template_filename(name))
                self.assertEqual(len(spec["template"]["sha256"]), 64)

    def test_fill_overrides(self):
        data = yaml.safe_load(fxb.make_fill("flat", member_name="Other", total=None, tables=None))
        self.assertEqual(data["values"]["member_name"], "Other")
        self.assertNotIn("total", data["values"])
        self.assertNotIn("tables", data)
        self.assertIn("attachments", data)

    def test_make_fill_does_not_mutate_the_defaults(self):
        fxb.make_fill("flat", member_name="Changed")
        self.assertEqual(fxb.fill_data("flat")["values"]["member_name"], "Testperson")

    def test_typed_looking_scalars_are_quoted_in_the_dump(self):
        text = fxb.make_fill("flat")
        self.assertIn("total: '1200.50'", text)
        self.assertIn("other_plan: 'no'", text)

    def test_write_fixture_creates_attachments_named_by_the_fill(self):
        written = fxb.write_fixture(Path(self.tmpdir) / "w", "flat")
        self.assertEqual([p.name for p in written.attachments], ["receipt-1.pdf", "receipt-2.pdf"])
        self.assertEqual([p.name for p in written.attachments if not p.exists()], [])
        self.assertEqual(
            sorted(os.listdir(written.root)),
            sorted([written.pdf.name, written.spec.name, written.fill.name, "receipts"]),
        )

    def test_write_all_writes_every_fixture_and_an_image_variant(self):
        written = fxb.write_all(Path(self.tmpdir) / "all")
        self.assertEqual([w.name for w in written], [*fxd.FIXTURE_NAMES, "flat"])
        self.assertTrue(
            all(w.pdf.exists() and w.spec.exists() and w.fill.exists() for w in written)
        )
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = fxb.main(["--out-dir", str(Path(self.tmpdir) / "again")])
        self.assertEqual(code, 0)
        self.assertEqual(len(buf.getvalue().splitlines()), len(written))


class TestAttachments(fxc.FormsCase):
    def test_text_pages_carry_their_tag_and_page_number(self):
        path = fxb.make_attachment(Path(self.tmpdir) / "t.pdf", pages=2, tag="q")
        with pymupdf.open(str(path)) as doc:
            self.assertEqual(
                [p.get_text().strip() for p in doc], ["attachment q page 1", "attachment q page 2"]
            )

    def test_image_pages_differ_only_in_pixels(self):
        a = fxb.make_attachment(Path(self.tmpdir) / "a.pdf", tag="a", image=True)
        b = fxb.make_attachment(Path(self.tmpdir) / "b.pdf", tag="b", image=True)
        with pymupdf.open(str(a)) as da, pymupdf.open(str(b)) as db:
            self.assertEqual(da[0].rect, db[0].rect)
            self.assertEqual(da[0].read_contents(), db[0].read_contents())
            self.assertEqual(da[0].get_text().strip(), "")
            self.assertEqual(len(da[0].get_images()), 1)
            self.assertNotEqual(
                da.extract_image(da[0].get_images()[0][0])["image"],
                db.extract_image(db[0].get_images()[0][0])["image"],
            )

    def test_same_tag_gives_identical_pixels(self):
        a = fxb.make_attachment(Path(self.tmpdir) / "a.pdf", tag="same", image=True)
        b = fxb.make_attachment(Path(self.tmpdir) / "b.pdf", tag="same", image=True)
        with pymupdf.open(str(a)) as da, pymupdf.open(str(b)) as db:
            self.assertEqual(
                da.extract_image(da[0].get_images()[0][0])["image"],
                db.extract_image(db[0].get_images()[0][0])["image"],
            )


class TestHelpers(fxc.FormsCase):
    def test_leaked_finds_whole_and_partial_sentinels(self):
        s = fxc.sentinel(7)
        self.assertEqual(len(s), 8)
        self.assertTrue(fxc.leaked(f"value {s} here", [s]))
        self.assertTrue(fxc.leaked(f"fragment {s[2:7]}", [s]))
        self.assertEqual(fxc.leaked("nothing to see", [s]), [])

    def test_sentinels_are_unique(self):
        self.assertEqual(len({fxc.sentinel(n) for n in range(100)}), 100)


if __name__ == "__main__":
    unittest.main()
