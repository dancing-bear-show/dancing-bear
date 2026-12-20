"""formats.py: parse + render per kind, rejection rules, worst-case strings."""

from __future__ import annotations

import datetime
import unittest

from forms.formats import (
    FormatError,
    format_value,
    parse_bool,
    parse_date,
    parse_integer,
    parse_money,
    worst_case,
)
from forms.spec_model import FieldKind, FieldSpec, OptionSpec
from tests.forms_tests.fixtures_case import sentinel


def field(kind: FieldKind, **kw) -> FieldSpec:
    return FieldSpec(name="x", pdf="x", kind=kind, **kw)


def render(spec_field: FieldSpec, raw: str):
    return format_value(spec_field, raw)


class TestMoney(unittest.TestCase):
    def test_plain_rendering_pads_to_decimals(self):
        for raw, want in (
            ("1200.50", "1200.50"),
            ("12.5", "12.50"),
            ("12", "12.00"),
            ("0", "0.00"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(render(field("money"), raw), [(None, want)])

    def test_thousands_and_symbol(self):
        spec = field("money", thousands=",", symbol="$")
        self.assertEqual(render(spec, "1234567.5"), [(None, "$1,234,567.50")])
        self.assertEqual(render(field("money", thousands=","), "999.99"), [(None, "999.99")])

    def test_fractional_digits_beyond_decimals_are_rejected_not_rounded(self):
        for raw in ("1.005", "0.001", "12.345"):
            with self.subTest(raw=raw):
                with self.assertRaises(FormatError):
                    render(field("money"), raw)

    def test_decimals_zero_accepts_whole_amounts_only(self):
        self.assertEqual(render(field("money", decimals=0), "42"), [(None, "42")])
        with self.assertRaises(FormatError):
            render(field("money", decimals=0), "42.5")

    def test_trailing_zero_beyond_decimals_is_still_rejected(self):
        # "12.500" has three fractional digits; the rule counts digits, not value
        with self.assertRaises(FormatError):
            render(field("money"), "12.500")

    def test_negative_needs_allow_negative(self):
        with self.assertRaises(FormatError):
            render(field("money"), "-12.00")

    def test_negative_rendering_minus_and_paren(self):
        minus = field("money", allow_negative=True, thousands=",")
        paren = field("money", allow_negative=True, thousands=",", negative="paren")
        self.assertEqual(render(minus, "-1234.5"), [(None, "-1,234.50")])
        self.assertEqual(render(paren, "-1234.5"), [(None, "(1,234.50)")])
        self.assertEqual(render(paren, "1234.5"), [(None, "1,234.50")])

    def test_split_dollars_cents(self):
        spec = field("money", split="dollars_cents", thousands=",", symbol="$")
        self.assertEqual(render(spec, "1234.56"), [("dollars", "$1,234"), ("cents", "56")])
        self.assertEqual(
            render(field("money", split="dollars_cents"), "5.07"),
            [("dollars", "5"), ("cents", "07")],
        )
        self.assertEqual(
            render(field("money", split="dollars_cents"), "5"), [("dollars", "5"), ("cents", "00")]
        )

    def test_split_negative_sign_rides_the_dollars_part(self):
        spec = field("money", split="dollars_cents", allow_negative=True)
        parts = dict(render(spec, "-12.34"))
        self.assertEqual(parts["cents"], "34")
        self.assertTrue(parts["dollars"].startswith("-"))

    def test_garbage_is_rejected(self):
        for raw in ("", "abc", "1e3", "NaN", "Infinity", "--1", "1.2.3", " "):
            with self.subTest(raw=raw):
                with self.assertRaises(FormatError):
                    render(field("money", allow_negative=True), raw)

    def test_parse_money_returns_decimal(self):
        from decimal import Decimal

        self.assertEqual(
            parse_money("0.10", field("money")) + parse_money("0.20", field("money")),
            Decimal("0.30"),
        )

    def test_money_digit_bound_is_a_format_error_for_parse_and_render(self):
        at_bound = "1" * 22 + ".11"  # 24 digits in total
        self.assertEqual(render(field("money"), at_bound), [(None, at_bound)])
        for raw in ("1" * 25, "1" * 23 + ".11", "-" + "1" * 30):
            with self.subTest(raw=len(raw)):
                with self.assertRaises(FormatError) as ctx:
                    parse_money(raw, field("money", allow_negative=True))
                self.assertEqual(ctx.exception.reason, "format")
                with self.assertRaises(FormatError):
                    render(field("money", allow_negative=True), raw)

    def test_wide_decimals_render_without_leaving_the_decimal_context(self):
        wide = field("money", decimals=40)
        self.assertEqual(render(wide, "1" * 20)[0][1], "1" * 20 + "." + "0" * 40)

    def test_error_text_never_contains_the_value(self):
        bad = sentinel(5)
        with self.assertRaises(FormatError) as ctx:
            render(field("money"), bad)
        self.assertNotIn(bad[:5], str(ctx.exception))
        self.assertEqual(ctx.exception.code, "E_BAD_VALUE")


class TestInteger(unittest.TestCase):
    def test_renders_without_leading_zeros(self):
        for raw, want in (("007", "7"), ("0", "0"), ("42", "42"), ("000", "0")):
            with self.subTest(raw=raw):
                self.assertEqual(render(field("integer"), raw), [(None, want)])

    def test_rejects_signs_grouping_fractions_and_text(self):
        for raw in ("-5", "+5", "1,000", "1.0", "", "abc", "1_0", " 5"):
            with self.subTest(raw=raw):
                with self.assertRaises(FormatError):
                    render(field("integer"), raw)

    def test_parse_integer(self):
        self.assertEqual(parse_integer("08"), 8)
        with self.assertRaises(FormatError):
            parse_integer("8.0")


class TestDate(unittest.TestCase):
    def test_orders_and_separators(self):
        cases = (
            (field("date"), "2026-01-15", "2026-01-15"),
            (field("date", order="dmy", sep="/"), "2026-01-15", "15/01/2026"),
            (field("date", order="mdy", sep="."), "2026-01-15", "01.15.2026"),
            (field("date", year=2), "2026-01-15", "26-01-15"),
        )
        for spec, raw, want in cases:
            with self.subTest(want=want):
                self.assertEqual(render(spec, raw), [(None, want)])

    def test_rejects_non_iso_and_impossible_dates(self):
        for raw in (
            "2026-13-01",
            "2026-02-30",
            "15/01/2026",
            "",
            "20260115",
            "2026-1-5",
            "tomorrow",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(FormatError):
                    render(field("date"), raw)

    def test_leap_day_is_accepted(self):
        self.assertEqual(render(field("date"), "2028-02-29"), [(None, "2028-02-29")])
        with self.assertRaises(FormatError):
            render(field("date"), "2027-02-29")

    def test_parse_date_returns_a_date_and_hides_the_value_on_error(self):
        self.assertEqual(parse_date("2026-01-02"), datetime.date(2026, 1, 2))
        bad = sentinel(6)
        with self.assertRaises(FormatError) as ctx:
            parse_date(bad)
        self.assertNotIn(bad[:5], str(ctx.exception))

    def test_date_split_default_parts(self):
        spec = field("date-split")
        self.assertEqual(
            render(spec, "1990-02-03"), [("year", "1990"), ("month", "02"), ("day", "03")]
        )

    def test_date_split_two_digit_year_and_zero_padding(self):
        parts = dict(render(field("date-split", year=2), "2005-07-09"))
        self.assertEqual(parts, {"year": "05", "month": "07", "day": "09"})

    def test_date_split_follows_the_declared_part_order(self):
        spec = field("date-split", parts=("day", "month", "year"))
        self.assertEqual([p for p, _ in render(spec, "1990-02-03")], ["day", "month", "year"])


class TestSplit(unittest.TestCase):
    spec = field("split", widths=(3, 2, 4))

    def test_parts_are_numbered_and_sized(self):
        self.assertEqual(
            render(self.spec, "000-11-2222"), [("1", "000"), ("2", "11"), ("3", "2222")]
        )

    def test_dash_and_space_are_stripped(self):
        self.assertEqual(render(self.spec, "000 11 2222"), render(self.spec, "000112222"))

    def test_wrong_length_is_rejected(self):
        for raw in ("00-11-222", "000-11-22222", ""):
            with self.subTest(raw=raw):
                with self.assertRaises(FormatError):
                    render(self.spec, raw)

    def test_charset_digits_rejects_letters_alnum_accepts_them(self):
        with self.assertRaises(FormatError):
            render(self.spec, "AB0-11-2222")
        alnum = field("split", widths=(2, 2, 1), charset="alnum")
        self.assertEqual(render(alnum, "AB-12-C"), [("1", "AB"), ("2", "12"), ("3", "C")])
        with self.assertRaises(FormatError):
            render(alnum, "AB-1!-C")


class TestCombTextChoiceCheckbox(unittest.TestCase):
    def test_comb_length_boundary(self):
        spec = field("comb", length=8)
        self.assertEqual(render(spec, "AB123456")[0][1].strip(), "AB123456")
        with self.assertRaises(FormatError):
            render(spec, "AB1234567")

    def test_comb_short_value_is_accepted_for_both_alignments(self):
        for align in ("left", "right"):
            with self.subTest(align=align):
                text = render(field("comb", length=8, align=align), "AB12")[0][1]
                self.assertEqual(text.strip(), "AB12")
                self.assertLessEqual(len(text), 8)

    def test_text_max_len_boundary(self):
        spec = field("text", max_len=5)
        self.assertEqual(render(spec, "abcde"), [(None, "abcde")])
        with self.assertRaises(FormatError):
            render(spec, "abcdef")

    def test_text_without_max_len_has_no_length_limit(self):
        self.assertEqual(render(field("text"), "x" * 500), [(None, "x" * 500)])

    def test_text_rejects_newlines_and_control_characters(self):
        for raw in ("a\nb", "a\x00b", "a\x07b", "a\rb"):
            with self.subTest(raw=repr(raw)):
                with self.assertRaises(FormatError):
                    render(field("text"), raw)

    def test_text_keeps_parentheses_and_backslashes(self):
        self.assertEqual(render(field("text"), r"Lee (Jr) a\b"), [(None, r"Lee (Jr) a\b")])

    def test_choice_returns_the_option_key_and_rejects_unknown(self):
        spec = field(
            "choice", options={"yes": OptionSpec("Yes", None), "no": OptionSpec("No", None)}
        )
        self.assertEqual(render(spec, "no"), [(None, "no")])
        with self.assertRaises(FormatError):
            render(spec, "maybe")
        with self.assertRaises(FormatError):
            render(spec, "NO")

    def test_checkbox_booleans(self):
        for raw, want in (
            ("true", "true"),
            ("TRUE", "true"),
            ("Yes", "true"),
            ("false", "false"),
            ("No", "false"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(render(field("checkbox"), raw), [(None, want)])
        for raw in ("maybe", "1", "", "y"):
            with self.subTest(raw=raw):
                with self.assertRaises(FormatError):
                    render(field("checkbox"), raw)

    def test_parse_bool(self):
        self.assertIs(parse_bool("YES"), True)
        self.assertIs(parse_bool("no"), False)
        with self.assertRaises(FormatError):
            parse_bool("2")


class TestWorstCase(unittest.TestCase):
    def test_text_without_max_len_has_no_worst_case(self):
        self.assertEqual(worst_case(field("text")), [])

    def test_text_is_max_len_wide_glyphs(self):
        self.assertEqual(worst_case(field("text", max_len=5)), [(None, "WWWWW")])

    def test_money_counts_grouping_symbol_and_parentheses(self):
        base = worst_case(field("money", thousands=","))[0][1]
        self.assertEqual(len(base), len("9,999,999.00"))
        dollar = worst_case(field("money", thousands=",", symbol="$"))[0][1]
        self.assertEqual(len(dollar), len(base) + 1)
        paren = worst_case(field("money", thousands=",", allow_negative=True, negative="paren"))[0][
            1
        ]
        self.assertEqual(len(paren), len(base) + 2)
        self.assertTrue(paren.startswith("(") and paren.endswith(")"))
        minus = worst_case(field("money", thousands=",", allow_negative=True))[0][1]
        self.assertEqual(len(minus), len(base) + 1)

    def test_money_respects_max_digits_and_decimals(self):
        text = worst_case(field("money", max_digits=3, decimals=1))[0][1]
        self.assertEqual(len(text), len("999.0"))

    def test_split_money_is_dollars_plus_zero_cents(self):
        parts = dict(worst_case(field("money", split="dollars_cents", thousands=",")))
        self.assertEqual(parts["cents"], "00")
        self.assertEqual(len(parts["dollars"]), len("9,999,999"))

    def test_integer_is_max_digits_zeros(self):
        self.assertEqual(worst_case(field("integer", max_digits=3)), [(None, "000")])

    def test_dates(self):
        self.assertEqual(worst_case(field("date")), [(None, "0000-00-00")])
        self.assertEqual(worst_case(field("date", sep="/", year=2)), [(None, "00/00/00")])
        self.assertEqual(
            worst_case(field("date-split")), [("year", "0000"), ("month", "00"), ("day", "00")]
        )

    def test_split_digits_vs_alnum(self):
        self.assertEqual(worst_case(field("split", widths=(3, 2))), [("1", "000"), ("2", "00")])
        self.assertEqual(
            worst_case(field("split", widths=(3, 2), charset="alnum")), [("1", "WWW"), ("2", "WW")]
        )

    def test_comb_is_length_cells(self):
        self.assertEqual(len(worst_case(field("comb", length=8))[0][1]), 8)


if __name__ == "__main__":
    unittest.main()
