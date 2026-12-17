"""spec.py: schema loading, validation errors, round trip and spec discovery."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from forms.spec import FORM_ID_RE, OptionSpec, SpecError, dump_spec, find_spec, parse_spec
from tests.forms_tests.fixtures import FormsCase, make_spec

ZERO_SHA = "0" * 64


def mini(fields: str, extra: str = "") -> str:
    """A minimal spec around ``fields`` (YAML text, indented under ``fields:``)."""
    return f"form: mini\ntemplate: {{path: t.pdf, sha256: {ZERO_SHA}}}\nfields:\n{fields}\n{extra}"


def swap(text: str, old: str, new: str) -> str:
    """str.replace that refuses to silently do nothing."""
    if old not in text:
        raise AssertionError(f"{old!r} not in spec text")
    return text.replace(old, new, 1)


class TestLoadsWorkedExample(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = parse_spec(make_spec("flat"))

    def test_top_level_values(self):
        self.assertEqual(self.spec.form, "sample-claim")
        self.assertEqual(self.spec.match, "full")
        self.assertEqual(len(self.spec.template_sha256), 64)
        self.assertEqual(self.spec.template_path, "blank_flat.pdf")

    def test_field_options_are_typed(self):
        dob = self.spec.fields["claimant_dob"]
        self.assertEqual(
            (dob.kind, dob.font, dob.parts), ("date-split", 7, ("year", "month", "day"))
        )
        balance = self.spec.fields["balance"]
        self.assertEqual((balance.negative, balance.allow_negative), ("paren", True))
        refund = self.spec.fields["refund"]
        self.assertEqual((refund.split, refund.decimals), ("dollars_cents", 2))
        self.assertEqual(self.spec.fields["tax_id"].widths, (3, 2, 4))
        self.assertEqual(self.spec.fields["total"].thousands, ",")

    def test_defaults(self):
        note = self.spec.fields["plan_paid"]
        self.assertEqual(
            (note.required, note.thousands, note.symbol, note.max_digits), (False, "", "", 7)
        )

    def test_choice_options_carry_label_on_and_pdf(self):
        rel = self.spec.fields["relationship"].options
        self.assertEqual(rel["self"], OptionSpec(label="Self", on="Choice1"))
        plan = self.spec.fields["other_plan"].options
        self.assertEqual(plan["yes"].pdf, "2.other_plan_yes")
        self.assertEqual(plan["no"].label, "No")

    def test_required_if_is_stored_canonically(self):
        plan_name = self.spec.fields["plan_name"]
        self.assertEqual(
            (plan_name.required_if_when, plan_name.required_if_is), ("other_plan", "yes")
        )

    def test_tables_ignore_and_rules(self):
        items = self.spec.tables["items"]
        self.assertEqual((items.slots, items.min_rows, items.unused_slots), (3, 1, "clear"))
        self.assertEqual(set(items.row), {"date", "amount"})
        self.assertEqual(self.spec.ignore, ("signature", "ClearData"))
        self.assertEqual(self.spec.ignore_prefixes, ("office_use.",))
        self.assertEqual([r.op for r in self.spec.rules], ["sum", "sum", "difference", "count"])

    def test_scalar_sum_operand_loads_as_a_one_tuple(self):
        first, second = self.spec.rules[0], self.spec.rules[1]
        self.assertEqual((first.of, first.equals), (("items.amount",), "total"))
        self.assertEqual(second.of, ("plan_paid", "balance"))

    def test_difference_rule_fields(self):
        rule = self.spec.rules[2]
        self.assertEqual((rule.a, rule.minus, rule.equals), ("total", ("plan_paid",), "balance"))

    def test_stride_spec_loads_base_stride_and_slot_pdf(self):
        spec = parse_spec(make_spec("stride"))
        lines = spec.tables["lines"]
        self.assertEqual(lines.stride, 8)
        self.assertEqual(lines.row["code"].base, 3)
        self.assertEqual(lines.row["fee"].slot_pdf, ("fee_a", "fee_b", "fee_c2"))
        self.assertEqual(lines.row["fee"].pdf, "")

    def test_per_option_pdf_leaves_field_pdf_empty(self):
        spec = parse_spec(make_spec("option"))
        self.assertEqual(spec.fields["delivery"].pdf, "")
        self.assertEqual(spec.fields["delivery"].options["pickup"].pdf, "opt_pickup")

    def test_every_fixture_spec_parses(self):
        for name in (
            "flat",
            "xfa",
            "comb",
            "radio",
            "swapped",
            "stride",
            "zero",
            "option",
            "shared",
        ):
            with self.subTest(name=name):
                self.assertEqual(parse_spec(make_spec(name)).form, name_to_form(name))

    def test_dump_round_trips(self):
        for name in ("flat", "stride", "option", "xfa"):
            with self.subTest(name=name):
                spec = parse_spec(make_spec(name))
                self.assertEqual(parse_spec(dump_spec(spec)), spec)


def name_to_form(name: str) -> str:
    return {"flat": "sample-claim"}.get(name, f"{name}-sample")


class TestChoiceShorthand(unittest.TestCase):
    def test_on_shorthand_desugars_to_a_true_option(self):
        spec = parse_spec(mini("  c: {pdf: box, kind: choice, label: Agree, on: Yes1}"))
        field = spec.fields["c"]
        self.assertEqual(field.options, {"true": OptionSpec(label="Agree", on="Yes1")})
        self.assertIsNone(field.on)

    def test_on_stays_on_a_checkbox(self):
        field = parse_spec(mini("  c: {pdf: box, kind: checkbox, label: Agree, on: Yes1}")).fields[
            "c"
        ]
        self.assertEqual((field.on, field.label, field.options), ("Yes1", "Agree", None))


class TestSpecErrors(unittest.TestCase):
    def assertSpecError(self, text: str, contains_path: str | None = None) -> SpecError:  # noqa: N802
        with self.assertRaises(SpecError) as ctx:
            parse_spec(text)
        self.assertEqual(ctx.exception.code, "E_SPEC")
        if contains_path is not None:
            self.assertIn(contains_path, ctx.exception.path)
        return ctx.exception

    def test_valid_minimal_spec_loads(self):
        self.assertEqual(parse_spec(mini("  a: {pdf: a, kind: text}")).form, "mini")

    def test_unknown_top_level_key(self):
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", "bogus: 1"))

    def test_unknown_kind(self):
        self.assertSpecError(mini("  a: {pdf: a, kind: textual}"), "a")

    def test_unknown_field_key(self):
        self.assertSpecError(mini("  a: {pdf: a, kind: text, colour: red}"))

    def test_sha256_must_be_64_hex(self):
        text = mini("  a: {pdf: a, kind: text}")
        self.assertSpecError(swap(text, ZERO_SHA, "0" * 63))
        self.assertSpecError(swap(text, ZERO_SHA, "g" * 64))

    def test_form_id_charset(self):
        for bad in ("Mini", "../x", "a b", ""):
            with self.subTest(bad=bad):
                self.assertSpecError(
                    swap(mini("  a: {pdf: a, kind: text}"), "form: mini", f'form: "{bad}"')
                )

    def test_font_must_be_a_positive_integer(self):
        for bad in ("0", "-3", "9.5", '"9"'):
            with self.subTest(font=bad):
                self.assertSpecError(mini(f"  a: {{pdf: a, kind: text, font: {bad}}}"))

    def test_kind_specific_option_on_the_wrong_kind(self):
        self.assertSpecError(mini("  a: {pdf: a, kind: text, decimals: 2}"))
        self.assertSpecError(mini("  a: {pdf: a, kind: money, widths: [3]}"))
        self.assertSpecError(mini("  a: {pdf: a, kind: text, length: 4}"))

    def test_part_placeholder_only_on_part_kinds(self):
        self.assertSpecError(mini("  a: {pdf: 'a.{part}', kind: text}"))
        self.assertSpecError(mini("  a: {pdf: 'a.{part}', kind: money}"))
        parse_spec(mini("  a: {pdf: 'a.{part}', kind: date-split}"))
        parse_spec(mini("  a: {pdf: 'a.{part}', kind: money, split: dollars_cents}"))

    def test_f_placeholder_needs_base_and_stride(self):
        table = "tables:\n  t:\n    slots: 2\n    row:\n      c: {pdf: 'f{f}', kind: text}"
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", table))
        table_ok = "tables:\n  t:\n    slots: 2\n    stride: 4\n    row:\n      c: {pdf: 'f{f}', base: 1, kind: text}"
        parse_spec(mini("  a: {pdf: a, kind: text}", table_ok))

    def test_n_and_i_placeholders_only_inside_tables(self):
        self.assertSpecError(mini("  a: {pdf: 'a{n}', kind: text}"))
        self.assertSpecError(mini("  a: {pdf: 'a{i}', kind: text}"))

    def test_width_forms_are_limited_to_one_through_nine_and_never_on_part(self):
        row = "tables:\n  t:\n    slots: 2\n    row:\n      c: {pdf: '%s', kind: text}"
        parse_spec(mini("  a: {pdf: a, kind: text}", row % "c{n:02}"))
        parse_spec(mini("  a: {pdf: a, kind: text}", row % "c{i:09}"))
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", row % "c{n:010}"))
        self.assertSpecError(mini("  a: {pdf: 'a.{part:02}', kind: date-split}"))

    def test_unknown_placeholder(self):
        self.assertSpecError(mini("  a: {pdf: 'a{zzz}', kind: text}"))

    def test_slot_pdf_only_on_table_columns(self):
        self.assertSpecError(mini("  a: {slot_pdf: [x, y], kind: text}"))

    def test_slot_pdf_length_must_equal_slots_and_exclude_pdf(self):
        row = "tables:\n  t:\n    slots: 3\n    row:\n      c: {%s kind: text}"
        parse_spec(mini("  a: {pdf: a, kind: text}", row % "slot_pdf: [x, y, z],"))
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", row % "slot_pdf: [x, y],"))
        self.assertSpecError(
            mini("  a: {pdf: a, kind: text}", row % "pdf: p, slot_pdf: [x, y, z],")
        )

    def test_choice_names_widgets_one_way_only(self):
        both = "  c:\n    kind: choice\n    pdf: grp\n    options:\n      a: {label: A, pdf: pa}\n      b: {label: B, pdf: pb}"
        self.assertSpecError(mini(both))
        partial = "  c:\n    kind: choice\n    options:\n      a: {label: A, pdf: pa}\n      b: {label: B}"
        self.assertSpecError(mini(partial))
        neither = "  c:\n    kind: choice\n    options:\n      a: {label: A}\n      b: {label: B}"
        self.assertSpecError(mini(neither))

    def test_split_needs_widths(self):
        self.assertSpecError(mini("  a: {pdf: 'a.{part}', kind: split}"))

    def test_money_split_requires_two_decimals(self):
        self.assertSpecError(
            mini("  a: {pdf: 'a.{part}', kind: money, split: dollars_cents, decimals: 3}")
        )

    def test_rule_operands_must_exist(self):
        text = mini(
            "  a: {pdf: a, kind: money}\n  b: {pdf: b, kind: money}",
            "rules:\n  - sum: {of: [a, ghost], equals: b}",
        )
        self.assertSpecError(text)

    def test_rule_vocabulary_is_closed(self):
        text = mini("  a: {pdf: a, kind: money}", "rules:\n  - eval: 'a > 1'")
        self.assertSpecError(text)

    def test_rule_operand_kinds_must_agree(self):
        fields = (
            "  a: {pdf: a, kind: money}\n  n: {pdf: n, kind: integer}\n  t: {pdf: t, kind: text}"
        )
        self.assertSpecError(mini(fields, "rules:\n  - sum: {of: [a, n], equals: a}"))
        self.assertSpecError(mini(fields, "rules:\n  - sum: {of: [t], equals: t}"))
        parse_spec(mini(fields, "rules:\n  - sum: {of: [a], equals: a}"))

    def test_count_target_must_be_integer(self):
        fields = "  a: {pdf: a, kind: money}"
        tables = "tables:\n  t:\n    slots: 2\n    row:\n      c: {pdf: 'c{n}', kind: text}\nrules:\n  - count: {of: t, equals: a}"
        self.assertSpecError(mini(fields, tables))

    def test_required_if_is_must_parse_for_the_controlling_kind(self):
        fields = "  flag: {pdf: f, kind: checkbox}\n  x: {pdf: x, kind: text, required_if: {when: flag, is: '%s'}}"
        parse_spec(mini(fields % "yes"))
        self.assertSpecError(mini(fields % "maybe"))
        date_fields = (
            "  d: {pdf: d, kind: date}\n  x: {pdf: x, kind: text, required_if: {when: d, is: '%s'}}"
        )
        parse_spec(mini(date_fields % "2026-01-02"))
        self.assertSpecError(mini(date_fields % "02/01/2026"))

    def test_required_if_controlling_field_must_exist(self):
        self.assertSpecError(mini("  x: {pdf: x, kind: text, required_if: {when: ghost, is: a}}"))

    def test_logical_name_collisions(self):
        table = "tables:\n  a:\n    slots: 1\n    row:\n      c: {pdf: c, kind: text}"
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", table))
        inject = "inject:\n  a: {page: 1, x: 1, y: 1, font: 9, align: left}"
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", inject))

    def test_inject_section_parses_when_names_are_distinct(self):
        inject = "inject:\n  z: {page: 2, x: 10.5, y: 20, font: 8, align: right}"
        spec = parse_spec(mini("  a: {pdf: a, kind: text}", inject))
        self.assertEqual(
            (spec.inject["z"].page, spec.inject["z"].x, spec.inject["z"].align), (2, 10.5, "right")
        )

    def test_yaml_syntax_error_reports_line_and_column_only(self):
        error = self.assertSpecError("form: mini\nfields: [QZXQ7k01\n  : : :\n")
        self.assertEqual(sorted(error.params), ["column", "line"])
        self.assertNotIn("QZXQ7", str(error))
        self.assertNotIn("QZXQ7", repr(error.params))

    def test_error_text_is_the_registered_template(self):
        from forms.report import MESSAGES

        error = self.assertSpecError(mini("  a: {pdf: a, kind: nope}"))
        self.assertEqual(str(error), MESSAGES["E_SPEC"].format(**error.params))

    def test_match_must_be_full_or_short(self):
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", "match: fuzzy"))

    def test_ignore_entries_are_exact_names_or_prefix_maps_only(self):
        parse_spec(mini("  a: {pdf: a, kind: text}", "ignore:\n  - x\n  - {prefix: 'p.'}"))
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", "ignore:\n  - {glob: 'p.*'}"))
        self.assertSpecError(mini("  a: {pdf: a, kind: text}", "ignore:\n  - [7]"))


class TestFormIdPattern(unittest.TestCase):
    def test_pattern_is_the_documented_charset(self):
        import re

        self.assertTrue(re.fullmatch(FORM_ID_RE, "sample-claim_2"))
        self.assertIsNone(re.fullmatch(FORM_ID_RE, "Sample"))
        self.assertIsNone(re.fullmatch(FORM_ID_RE, "a/b"))


class TestFindSpec(FormsCase):
    def _write(self, directory: str, form: str = "f1", text: str = "x: 1") -> str:
        path = Path(directory) / f"{form}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)

    def _find(
        self, form="f1", *, explicit=None, fill_dir=None, fill_path=None, env=None, home=None
    ):
        from unittest import mock

        fill_dir = fill_dir or os.path.join(self.tmpdir, "fill")
        fill_path = fill_path or os.path.join(fill_dir, "f1.fill.yaml")
        patch = {"HOME": home or os.path.join(self.tmpdir, "home")}
        patch["DANCING_BEAR_FORMS_DIR"] = env if env is not None else ""
        with mock.patch.dict(os.environ, patch):
            return find_spec(form, explicit=explicit, fill_dir=fill_dir, fill_path=fill_path)

    def test_explicit_path_wins_over_everything(self):
        explicit = self._write(os.path.join(self.tmpdir, "e"))
        env = os.path.join(self.tmpdir, "env")
        self._write(env)
        self._write(os.path.join(self.tmpdir, "fill"))
        self.assertEqual(self._find(explicit=explicit, env=env), explicit)

    def test_env_dir_beats_home_config_and_fill_dir(self):
        env = os.path.join(self.tmpdir, "env")
        want = self._write(env)
        self._write(os.path.join(self.tmpdir, "home", ".config", "dancing-bear", "forms"))
        self._write(os.path.join(self.tmpdir, "fill"))
        self.assertEqual(self._find(env=env), want)

    def test_home_config_beats_fill_dir(self):
        want = self._write(os.path.join(self.tmpdir, "home", ".config", "dancing-bear", "forms"))
        self._write(os.path.join(self.tmpdir, "fill"))
        self.assertEqual(self._find(), want)

    def test_fill_dir_is_the_last_resort(self):
        want = self._write(os.path.join(self.tmpdir, "fill"))
        self.assertEqual(self._find(), want)

    def test_none_found_is_spec_not_found(self):
        with self.assertRaises(SpecError) as ctx:
            self._find()
        self.assertEqual(ctx.exception.code, "E_SPEC_NOT_FOUND")

    def test_never_selects_the_fill_file_itself(self):
        fill = self._write(os.path.join(self.tmpdir, "fill"), "f1", "form: f1")
        with self.assertRaises(SpecError) as ctx:
            self._find(fill_path=fill)
        self.assertEqual(ctx.exception.code, "E_SPEC_NOT_FOUND")

    def test_fill_itself_skipped_but_next_candidate_still_found(self):
        fill = self._write(os.path.join(self.tmpdir, "fill"), "f1", "form: f1")
        env = os.path.join(self.tmpdir, "env")
        want = self._write(env)
        self.assertEqual(self._find(fill_path=fill, env=env), want)

    def test_invalid_form_id_is_a_fill_error_before_any_path_is_built(self):
        for bad in ("../../x", "A", "a/b", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(SpecError) as ctx:
                    self._find(form=bad)
                self.assertEqual(ctx.exception.code, "E_FILL")


if __name__ == "__main__":
    unittest.main()
