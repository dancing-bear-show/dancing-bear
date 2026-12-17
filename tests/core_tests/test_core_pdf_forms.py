"""Tests for core.pdf_forms AcroForm field helpers."""

import pathlib
import unittest
from typing import Any

from core import pdf_forms as pdf_forms_module
from core.pdf_forms import (
    FALLBACK_FONT_SIZE,
    fill_text_fields,
    font_size_for,
    format_da,
    pdf_string,
    set_checkbox,
    set_text_field,
)

# A synthetic size table: the caller owns per-field sizes now, so the tests
# supply their own. The names mimic a form's narrow cells (date parts, phone
# segments) and a currency column; they belong to no real form.
SIZES = {
    "birthDate": 7,
    "2.phone.": 7,
    "4.dob.": 7,
    "5.signed.": 7,
    "3.amount": 8,
}


def _untyped(func: Any) -> Any:
    """Return ``func`` typed as Any, so a call omitting a required keyword
    type-checks and the TypeError is raised at run time, where it is asserted."""
    return func


class TestFontSizeFor(unittest.TestCase):
    def test_narrow_date_and_phone_cells_shrink(self):
        for field in (
            "birthDateYear",
            "birthDateMonth",
            "birthDateDay",
            "2.phone.area",
            "2.phone.number1",
            "2.phone.number2",
            "5.signed.day",
        ):
            self.assertEqual(font_size_for(field, SIZES), 7, field)

    def test_repeated_row_suffixes_match_by_prefix(self):
        # Repeated rows are named 4.dob.year, 4.dob.year2, ... A prefix rule
        # must cover every row without enumerating the suffixes.
        for field in ("4.dob.year", "4.dob.year2", "4.dob.month3", "4.dob.day4"):
            self.assertEqual(font_size_for(field, SIZES), 7, field)

    def test_currency_fields_use_intermediate_size(self):
        self.assertEqual(font_size_for("3.amount.0", SIZES), 8)
        self.assertEqual(font_size_for("3.amount.5", SIZES), 8)

    def test_wide_fields_keep_template_default(self):
        for field in ("lastName", "firstName", "memberId", "addressLine1"):
            self.assertEqual(font_size_for(field, SIZES), FALLBACK_FONT_SIZE, field)

    def test_unknown_field_uses_fallback(self):
        self.assertEqual(font_size_for("someBrandNewField", SIZES), FALLBACK_FONT_SIZE)
        self.assertEqual(font_size_for("anything", {}), 9)

    def test_explicit_fallback_overrides_the_default(self):
        self.assertEqual(font_size_for("unmatched", SIZES, fallback=11), 11)

    def test_longest_prefix_wins_regardless_of_mapping_order(self):
        sizes = {"4.": 9, "4.dob.": 7, "4.dob.year": 6}
        self.assertEqual(font_size_for("4.dob.year", sizes), 6)
        self.assertEqual(font_size_for("4.dob.month", sizes), 7)
        self.assertEqual(font_size_for("4.other", sizes), 9)

    def test_custom_sizes_apply(self):
        self.assertEqual(font_size_for("lastName", {"lastName": 5}), 5)

    def test_sizes_is_required(self):
        # No default table: a caller that passes none fails loudly rather
        # than silently getting a form-specific size map.
        with self.assertRaises(TypeError):
            _untyped(font_size_for)("lastName")

    def test_caller_table_is_not_mutated(self):
        sizes = {"lastName": 5}
        font_size_for("lastName", sizes)
        self.assertEqual(sizes, {"lastName": 5})


class TestNoFormKnowledgeInCore(unittest.TestCase):
    """core.pdf_forms carries no default size table and no form-specific text.

    The removed attribute name and the form-specific strings are built from
    parts so a repo-wide grep for them stays empty.
    """

    REMOVED_ATTR = "DEFAULT_" + "FONT_SIZES"
    FORBIDDEN = (
        "Sun" + " Life",
        "E" + "HC",
        "H" + "SA",
        "date" + "OfBirth",
        "day" + "_phone",
        "total" + "_claimed",
    )

    def _source(self) -> str:
        return pathlib.Path(pdf_forms_module.__file__).read_text(encoding="utf-8")

    def test_removed_size_table_attribute_is_gone(self):
        self.assertFalse(hasattr(pdf_forms_module, self.REMOVED_ATTR))
        self.assertNotIn(self.REMOVED_ATTR, pdf_forms_module.__all__)

    def test_source_has_no_form_specific_strings(self):
        source = self._source()
        for needle in (self.REMOVED_ATTR, *self.FORBIDDEN):
            self.assertNotIn(needle, source, needle)

    def test_source_never_imports_the_legacy_module_name(self):
        self.assertNotIn("import " + "fitz", self._source())


class TestPdfString(unittest.TestCase):
    def test_plain_value_is_simply_wrapped(self):
        self.assertEqual(pdf_string("Testperson"), "(Testperson)")

    def test_escapes_backslash(self):
        # Unescaped, the backslash is consumed as an escape introducer and the
        # value round-trips as "backslash" -- silent data loss, no error.
        self.assertEqual(pdf_string(r"back\slash"), r"(back\\slash)")

    def test_escapes_unbalanced_closing_paren(self):
        # Unescaped, this closes the string early and the remainder parses as
        # dictionary syntax: FzErrorSyntax: invalid key in dict.
        self.assertEqual(pdf_string("un)balanced"), r"(un\)balanced)")

    def test_escapes_unbalanced_opening_paren(self):
        self.assertEqual(pdf_string("Smith (Jr"), r"(Smith \(Jr)")

    def test_escapes_balanced_parens_too(self):
        # Balanced parens happen to survive unescaped, which is exactly why
        # this bug hides: escaping must not depend on the value being lucky.
        self.assertEqual(pdf_string("Smith (Jr)"), r"(Smith \(Jr\))")

    def test_backslash_escaped_before_parens(self):
        # Order matters: escaping parens first would then double-escape the
        # backslashes those escapes introduced.
        self.assertEqual(pdf_string(r"a\(b"), r"(a\\\(b)")

    def test_empty_value(self):
        self.assertEqual(pdf_string(""), "()")


class TestFormatDa(unittest.TestCase):
    def test_wraps_value_in_pdf_string_parentheses(self):
        # xref_set_key writes the value verbatim. Without the parentheses this
        # is not a PDF string literal, /DA silently stores null, and viewers
        # auto-size the text LARGER than the template default.
        self.assertEqual(format_da(7), "(0 g /Helv 7 Tf)")

    def test_honours_font_and_colour_overrides(self):
        self.assertEqual(format_da(9, font="TiRo", color="0.5 g"), "(0.5 g /TiRo 9 Tf)")


class FakeWidget:
    """Stand-in for a PyMuPDF widget, matching the attributes used here."""

    def __init__(self, field_name, xref, field_type_string, states=None):
        self.field_name = field_name
        self.xref = xref
        self.field_type_string = field_type_string
        self._states = states

    def button_states(self):
        return self._states


class FakeDoc:
    """Minimal pymupdf.Document double recording every xref_set_key write."""

    def __init__(self, pages):
        self._pages = pages
        self.writes = []

    @property
    def page_count(self):
        return len(self._pages)

    def __getitem__(self, pno):
        page = self._pages[pno]

        class _Page:
            @staticmethod
            def widgets():
                return page

        return _Page()

    def xref_set_key(self, xref, key, value):
        self.writes.append((xref, key, value))

    def written(self, xref, key):
        for x, k, v in self.writes:
            if (x, k) == (xref, key):
                return v
        return None


class TestSetTextField(unittest.TestCase):
    def _doc(self):
        return FakeDoc(
            [
                [
                    FakeWidget("lastName", 10, "Text"),
                    FakeWidget("2.phone.area", 11, "Text"),
                    FakeWidget("1.language", 12, "CheckBox", {"normal": ["Off", "Eng"]}),
                ]
            ]
        )

    def test_writes_value_and_sized_da_and_clears_appearance(self):
        doc = self._doc()
        self.assertEqual(set_text_field(doc, "2.phone.area", "416", sizes=SIZES), 1)
        self.assertEqual(doc.written(11, "V"), "(416)")
        self.assertEqual(doc.written(11, "DA"), "(0 g /Helv 7 Tf)")
        # The cached appearance stream must be dropped or the viewer keeps
        # rendering the old text at the old size.
        self.assertEqual(doc.written(11, "AP"), "null")

    def test_wide_field_keeps_default_size(self):
        doc = self._doc()
        set_text_field(doc, "lastName", "Testperson", sizes=SIZES)
        self.assertEqual(doc.written(10, "DA"), "(0 g /Helv 9 Tf)")

    def test_ignores_non_text_widgets_with_the_same_name(self):
        doc = self._doc()
        self.assertEqual(set_text_field(doc, "1.language", "Eng", sizes=SIZES), 0)
        self.assertEqual(doc.writes, [])

    def test_returns_zero_when_no_widget_matches(self):
        doc = self._doc()
        self.assertEqual(set_text_field(doc, "renamedOnNewTemplate", "x", sizes=SIZES), 0)

    def test_escapes_pdf_syntax_in_the_written_value(self):
        # A surname carrying a paren is ordinary; unescaped it either corrupts
        # the value or raises FzErrorSyntax when the PDF is parsed.
        doc = self._doc()
        set_text_field(doc, "lastName", "Smith (Jr", sizes=SIZES)
        self.assertEqual(doc.written(10, "V"), r"(Smith \(Jr)")

    def test_sizes_keyword_is_required(self):
        with self.assertRaises(TypeError):
            _untyped(set_text_field)(self._doc(), "lastName", "x")


class TestFillTextFields(unittest.TestCase):
    def _doc(self):
        return FakeDoc([[FakeWidget("lastName", 10, "Text"), FakeWidget("firstName", 11, "Text")]])

    def test_fills_all_fields_and_reports_counts(self):
        doc = self._doc()
        counts = fill_text_fields(doc, {"lastName": "Testperson", "firstName": "Alex"}, sizes=SIZES)
        self.assertEqual(counts, {"lastName": 1, "firstName": 1})
        self.assertEqual(doc.written(10, "V"), "(Testperson)")
        self.assertEqual(doc.written(11, "V"), "(Alex)")

    def test_raises_on_unmatched_field_by_default(self):
        # A template revision that renames a field would otherwise produce a
        # blank form with no error at all.
        with self.assertRaises(KeyError) as ctx:
            fill_text_fields(self._doc(), {"lastName": "Testperson", "gone": "x"}, sizes=SIZES)
        self.assertIn("gone", str(ctx.exception))

    def test_require_all_false_tolerates_unmatched_fields(self):
        counts = fill_text_fields(
            self._doc(), {"lastName": "Testperson", "gone": "x"}, sizes=SIZES, require_all=False
        )
        self.assertEqual(counts, {"lastName": 1, "gone": 0})

    def test_sizes_keyword_is_required(self):
        with self.assertRaises(TypeError):
            _untyped(fill_text_fields)(self._doc(), {"lastName": "x"})


class TestSetCheckbox(unittest.TestCase):
    def _pair(self):
        # A Yes/No pair: ONE field name, two widgets, distinguished only by
        # their on-state. This is the shape that makes name-level setting tick
        # both boxes at once.
        return FakeDoc(
            [
                [
                    FakeWidget("2.other_plan", 20, "CheckBox", {"normal": ["Off", "Yes"]}),
                    FakeWidget("2.other_plan", 21, "CheckBox", {"normal": ["Off", "No"]}),
                ]
            ]
        )

    def test_ticks_only_the_matching_widget_of_a_shared_name_pair(self):
        doc = self._pair()
        self.assertEqual(set_checkbox(doc, "2.other_plan", "Yes"), 2)
        self.assertEqual(doc.written(20, "AS"), "/Yes")
        self.assertEqual(doc.written(20, "V"), "/Yes")
        # The sibling must be explicitly turned off, not merely left alone.
        self.assertEqual(doc.written(21, "AS"), "/Off")
        self.assertEqual(doc.written(21, "V"), "null")

    def test_none_clears_both_widgets(self):
        doc = self._pair()
        set_checkbox(doc, "2.other_plan", None)
        self.assertEqual(doc.written(20, "AS"), "/Off")
        self.assertEqual(doc.written(21, "AS"), "/Off")

    def test_unknown_on_state_clears_rather_than_guessing(self):
        doc = self._pair()
        set_checkbox(doc, "2.other_plan", "Maybe")
        self.assertEqual(doc.written(20, "AS"), "/Off")
        self.assertEqual(doc.written(21, "AS"), "/Off")

    def test_tolerates_widget_with_no_button_states(self):
        # button_states() returns None for non-button widgets, and a button
        # may carry {"normal": None}. Neither may raise.
        doc = FakeDoc(
            [
                [
                    FakeWidget("cb", 30, "CheckBox", None),
                    FakeWidget("cb", 31, "CheckBox", {"normal": None}),
                ]
            ]
        )
        self.assertEqual(set_checkbox(doc, "cb", "Yes"), 2)
        self.assertEqual(doc.written(30, "AS"), "/Off")
        self.assertEqual(doc.written(31, "AS"), "/Off")

    def test_ignores_text_widgets_with_the_same_name(self):
        doc = FakeDoc([[FakeWidget("shared", 40, "Text")]])
        self.assertEqual(set_checkbox(doc, "shared", "Yes"), 0)
        self.assertEqual(doc.writes, [])


if __name__ == "__main__":
    unittest.main()
