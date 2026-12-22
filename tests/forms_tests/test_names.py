"""names.py: placeholder expansion, match modes, ignore handling, resolution."""

from __future__ import annotations

import dataclasses
import unittest

from forms.inspect import list_fields
from forms.names import expand, expand_pattern, match_name, resolve
from forms.spec import parse_spec
from tests.forms_tests.fixtures_build import make_spec
from tests.forms_tests.fixtures_case import FormsCase, mini


class TestExpandPattern(unittest.TestCase):
    def test_numeric_placeholders(self):
        self.assertEqual(expand_pattern("a{n}", n=3), "a3")
        self.assertEqual(expand_pattern("a{i}", i=0), "a0")
        self.assertEqual(expand_pattern("{n}.{i}", n=2, i=1), "2.1")

    def test_width_forms_zero_pad(self):
        self.assertEqual(expand_pattern("f1_{f:02}[0]", f=3), "f1_03[0]")
        self.assertEqual(expand_pattern("f1_{f:02}[0]", f=19), "f1_19[0]")
        self.assertEqual(expand_pattern("r{n:03}", n=7), "r007")
        self.assertEqual(expand_pattern("r{i:02}", i=5), "r05")

    def test_width_never_truncates(self):
        self.assertEqual(expand_pattern("r{n:02}", n=123), "r123")

    def test_part_and_f(self):
        self.assertEqual(expand_pattern("4.DOB.{part}", part="year"), "4.DOB.year")
        self.assertEqual(expand_pattern("f{f}", f=11), "f11")

    def test_n_omit_first_empties_slot_one_only(self):
        self.assertEqual(expand_pattern("year{n}", n=1, n_omit_first=True), "year")
        self.assertEqual(expand_pattern("year{n}", n=2, n_omit_first=True), "year2")
        self.assertEqual(expand_pattern("year{n:02}", n=1, n_omit_first=True), "year")
        self.assertEqual(expand_pattern("year{n}", n=1, n_omit_first=False), "year1")

    def test_errors(self):
        for pattern, kwargs in (
            ("a{zzz}", {"n": 1}),
            ("a{n}", {}),
            ("a{part:02}", {"part": "year"}),
            ("a{part}", {}),
        ):
            with self.subTest(pattern=pattern):
                with self.assertRaises(ValueError):
                    expand_pattern(pattern, **kwargs)


class TestMatchName(unittest.TestCase):
    full = "topmostSubform[0].Page1[0].f1_14[0]"

    def test_full_mode_is_exact_and_dots_are_part_of_the_name(self):
        self.assertTrue(match_name("3.total_claimed.2", "3.total_claimed.2", "full"))
        self.assertFalse(match_name("3.total_claimed", "3.total_claimed.2", "full"))
        self.assertFalse(match_name("f1_14[0]", self.full, "full"))

    def test_short_mode_matches_trailing_segments(self):
        self.assertTrue(match_name("f1_14[0]", self.full, "short"))
        self.assertTrue(match_name("Page1[0].f1_14[0]", self.full, "short"))
        self.assertTrue(match_name(self.full, self.full, "short"))

    def test_short_mode_never_matches_partial_segments_or_wrong_pages(self):
        self.assertFalse(match_name("1_14[0]", self.full, "short"))
        self.assertFalse(match_name("Page2[0].f1_14[0]", self.full, "short"))
        self.assertFalse(match_name("Page1[0]", self.full, "short"))


class TestExpandSpec(unittest.TestCase):
    def setUp(self) -> None:
        self.flat = expand(parse_spec(make_spec("flat")))
        self.by_key = {e.key: e for e in self.flat}

    def test_scalar_field(self):
        entry = self.by_key["member_name"]
        self.assertEqual(
            (entry.pdf, entry.logical, entry.table, entry.row, entry.part),
            ("lastName", "member_name", None, None, None),
        )

    def test_date_split_split_and_money_parts(self):
        self.assertEqual(self.by_key["claimant_dob.year"].pdf, "4.DOB.year")
        self.assertEqual(self.by_key["claimant_dob.day"].part, "day")
        self.assertEqual(self.by_key["tax_id.2"].pdf, "1.taxid.2")
        self.assertEqual(self.by_key["refund.dollars"].pdf, "6.refund.dollars")
        self.assertEqual(self.by_key["refund.cents"].pdf, "6.refund.cents")

    def test_table_slots_are_one_based_keys_with_zero_based_i(self):
        self.assertEqual(self.by_key["items[1].amount"].pdf, "3.total_claimed.0")
        self.assertEqual(self.by_key["items[3].date"].pdf, "3.item_date.2")
        self.assertEqual(
            (self.by_key["items[2].date"].table, self.by_key["items[2].date"].row), ("items", 2)
        )
        self.assertEqual(len([e for e in self.flat if e.table == "items"]), 6)

    def test_per_option_pdf(self):
        self.assertEqual(self.by_key["other_plan.yes"].pdf, "2.other_plan_yes")
        self.assertEqual(self.by_key["other_plan.no"].option, "no")

    def test_group_choice_has_one_entry_per_field_pdf(self):
        self.assertEqual(self.by_key["relationship"].pdf, "2.relationship")
        self.assertIsNone(self.by_key["relationship"].option)

    def test_expansion_is_deterministic(self):
        self.assertEqual(expand(parse_spec(make_spec("flat"))), self.flat)

    def test_stride_zero_pad_and_slot_pdf(self):
        entries = expand(parse_spec(make_spec("stride")))
        codes = [e.pdf for e in entries if e.logical == "code"]
        fees = [e.pdf for e in entries if e.logical == "fee"]
        self.assertEqual(codes, ["f1_03[0]", "f1_11[0]", "f1_19[0]"])
        self.assertEqual(fees, ["fee_a", "fee_b", "fee_c2"])

    def test_n_omit_first_in_a_table(self):
        extra = "tables:\n  t:\n    slots: 3\n    n_omit_first: true\n    row:\n      y: {pdf: 'year{n}', kind: text}"
        entries = expand(parse_spec(mini("  a: {pdf: a, kind: text}", extra)))
        self.assertEqual([e.pdf for e in entries if e.table == "t"], ["year", "year2", "year3"])

    def test_part_pdf_gives_explicit_names(self):
        text = mini("  d: {kind: date-split, part_pdf: {year: yy, month: mm, day: dd}}")
        entries = expand(parse_spec(text))
        self.assertEqual(
            {e.part: e.pdf for e in entries}, {"year": "yy", "month": "mm", "day": "dd"}
        )


class TestResolve(FormsCase):
    def resolution(self, name: str = "flat", spec_text: str | None = None):
        fx = self.fixture(name)
        spec = parse_spec(spec_text or make_spec(name))
        return resolve(spec, list_fields(fx.pdf)), spec

    def test_flat_spec_resolves_everything(self):
        res, spec = self.resolution()
        self.assertEqual(res.findings, [])
        self.assertEqual(res.unmapped, [])
        # a radio group is one Expanded entry bound to every widget of the group
        self.assertEqual(
            sorted({item.expanded.key for item in res.resolved}),
            sorted(entry.key for entry in expand(spec)),
        )
        for item in res.resolved:
            self.assertEqual(item.info.name, item.expanded.pdf)

    def test_ignore_entries_exact_and_prefix(self):
        res, _ = self.resolution()
        self.assertEqual(
            sorted(i.name for i in res.ignored), ["ClearData", "office_use.note", "signature"]
        )

    def test_without_ignore_those_widgets_are_unmapped(self):
        text = make_spec("flat")
        head, _ = text.split("ignore:")
        tail = text[text.index("rules:") :]
        res, _ = self.resolution(spec_text=head + tail)
        self.assertEqual(
            sorted(i.name for i in res.unmapped), ["ClearData", "office_use.note", "signature"]
        )
        self.assertEqual(res.ignored, [])

    def test_a_mapped_widget_is_never_ignored(self):
        text = make_spec("flat").replace("  - signature\n", "  - signature\n  - lastName\n")
        res, _ = self.resolution(spec_text=text)
        self.assertNotIn("lastName", [i.name for i in res.ignored])
        self.assertIn("lastName", [r.info.name for r in res.resolved])

    def test_missing_name_is_unresolved(self):
        text = make_spec("flat").replace("pdf: lastName", "pdf: lastNam")
        res, _ = self.resolution(spec_text=text)
        self.assertEqual([f.code for f in res.findings], ["E_UNRESOLVED"])
        self.assertEqual(res.findings[0].level, "error")
        self.assertNotIn("member_name", [r.expanded.logical for r in res.resolved])

    def test_short_match_resolves_by_trailing_segments(self):
        res, _ = self.resolution("xfa")
        self.assertEqual(res.findings, [])
        got = {r.expanded.logical: r.info.name for r in res.resolved}
        self.assertEqual(got["first"], "topmostSubform[0].Page1[0].f1_14[0]")
        self.assertEqual(got["second"], "topmostSubform[0].Page2[0].f1_14[0]")
        self.assertEqual(got["third"], "topmostSubform[0].Page1[0].f1_15[0]")

    def test_ambiguous_short_name_is_an_error_not_a_silent_pick(self):
        text = make_spec("xfa").replace('"Page1[0].f1_14[0]"', '"f1_14[0]"')
        res, _ = self.resolution("xfa", text)
        self.assertEqual([f.code for f in res.findings], ["E_UNRESOLVED"])
        self.assertNotIn("first", [r.expanded.logical for r in res.resolved])

    def test_stride_resolution_with_zero_padded_names(self):
        res, _ = self.resolution("stride")
        self.assertEqual(res.findings, [])
        names = [r.info.name for r in res.resolved if r.expanded.logical == "code"]
        self.assertEqual(names, ["f1_03[0]", "f1_11[0]", "f1_19[0]"])

    def test_wrong_stride_base_is_unresolved(self):
        text = make_spec("stride").replace("base: 3", "base: 4")
        res, _ = self.resolution("stride", text)
        self.assertEqual({f.code for f in res.findings}, {"E_UNRESOLVED"})
        self.assertEqual(len(res.findings), 3)

    def test_per_option_pdf_binds_each_option_widget(self):
        res, _ = self.resolution("option")
        self.assertEqual(res.findings, [])
        self.assertEqual(
            {r.expanded.option: r.info.name for r in res.resolved},
            {"mail": "opt_mail", "pickup": "opt_pickup", "courier": "opt_courier"},
        )

    def test_prefix_ignore_compares_against_full_names_in_short_mode(self):
        text = mini(
            '  first: {pdf: "Page1[0].f1_14[0]", kind: text}',
            "ignore:\n  - {prefix: 'topmostSubform[0].Page2[0].'}",
            match="short",
        )
        res, _ = self.resolution("xfa", text)
        self.assertEqual([i.name for i in res.ignored], ["topmostSubform[0].Page2[0].f1_14[0]"])
        self.assertEqual([i.name for i in res.unmapped], ["topmostSubform[0].Page1[0].f1_15[0]"])


class TestExpandEdges(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = parse_spec(mini("  a: {pdf: a, kind: text}"))

    def test_spec_without_fields_or_tables_expands_to_empty_list(self):
        empty = dataclasses.replace(self.spec, fields={}, tables={})
        self.assertEqual(expand(empty), [])
        self.assertEqual([e.key for e in expand(self.spec)], ["a"])

    def test_unfilled_placeholder_in_top_level_field_raises_value_error(self):
        field = dataclasses.replace(self.spec.fields["a"], pdf="a{n}")
        bad = dataclasses.replace(self.spec, fields={"a": field})
        with self.assertRaisesRegex(ValueError, r"unfilled placeholder \{n\}"):
            expand(bad)


if __name__ == "__main__":
    unittest.main()
