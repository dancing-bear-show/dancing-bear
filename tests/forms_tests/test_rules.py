"""rules.py: each of the five rule operations, pass and fail, per-kind required_if."""

from __future__ import annotations

import unittest

from forms.fillfile import parse_fill
from forms.rules import check_rules
from forms.spec import parse_spec
from tests.forms_tests.fixtures_case import FormsCase

HEAD = f"""\
form: rules
template: {{path: t.pdf, sha256: {"0" * 64}}}
fields:
  a: {{pdf: a, kind: money}}
  b: {{pdf: b, kind: money}}
  total: {{pdf: total, kind: money}}
  n: {{pdf: n, kind: integer}}
  m: {{pdf: m, kind: integer}}
  k: {{pdf: k, kind: integer}}
  flag: {{pdf: flag, kind: checkbox}}
  mode:
    kind: choice
    pdf: mode
    options:
      one: {{label: One, on: o1}}
      two: {{label: Two, on: o2}}
  day: {{pdf: day, kind: date}}
  qty: {{pdf: qty, kind: integer}}
  txt: {{pdf: txt, kind: text}}
  other: {{pdf: other, kind: text}}
  d1: {{pdf: d1, kind: date}}
  d2: {{pdf: d2, kind: date}}
  t1: {{pdf: t1, kind: text}}
  t2: {{pdf: t2, kind: text}}
tables:
  rows:
    slots: 4
    row:
      amt: {{pdf: "r{{n}}", kind: money}}
"""


def run(rule_yaml: str, values: dict[str, str] | None = None, rows: list[str] | None = None):
    spec = parse_spec(f"{HEAD}rules:\n  - {rule_yaml}\n")
    lines = ["form: rules", "values:"]
    lines += [f"  {k}: '{v}'" for k, v in (values or {}).items()] or ["  {}"]
    if rows is not None:
        lines += ["tables:", "  rows:"] + [f"    - {{amt: '{r}'}}" for r in rows]
    return check_rules(spec, parse_fill("\n".join(lines) + "\n"))


class TestSum(unittest.TestCase):
    def test_single_operand_passes_and_fails(self):
        rule = "sum: {of: a, equals: total}"
        self.assertEqual(run(rule, {"a": "10.00", "total": "10.00"}), [])
        self.assertEqual([f.code for f in run(rule, {"a": "10.00", "total": "11.00"})], ["E_RULE"])

    def test_list_operands_pass_and_fail(self):
        rule = "sum: {of: [a, b], equals: total}"
        self.assertEqual(run(rule, {"a": "1.10", "b": "2.20", "total": "3.30"}), [])
        self.assertEqual(
            [f.code for f in run(rule, {"a": "1.10", "b": "2.20", "total": "3.31"})], ["E_RULE"]
        )

    def test_decimal_arithmetic_is_exact(self):
        self.assertEqual(
            run("sum: {of: [a, b], equals: total}", {"a": "0.10", "b": "0.20", "total": "0.30"}), []
        )

    def test_table_column_operand(self):
        rule = "sum: {of: rows.amt, equals: total}"
        self.assertEqual(run(rule, {"total": "3.00"}, rows=["1.00", "2.00"]), [])
        self.assertEqual(
            [f.code for f in run(rule, {"total": "3.50"}, rows=["1.00", "2.00"])], ["E_RULE"]
        )

    def test_missing_optional_operand_counts_as_zero(self):
        self.assertEqual(
            run("sum: {of: [a, b], equals: total}", {"a": "5.00", "total": "5.00"}), []
        )
        self.assertEqual(
            len(run("sum: {of: [a, b], equals: total}", {"a": "5.00", "total": "6.00"})), 1
        )

    def test_missing_target_skips_the_rule(self):
        self.assertEqual(run("sum: {of: [a, b], equals: total}", {"a": "5.00", "b": "1.00"}), [])

    def test_empty_target_counts_as_missing_and_skips(self):
        self.assertEqual(run("sum: {of: a, equals: total}", {"a": "5.00", "total": ""}), [])

    def test_integer_sum(self):
        rule = "sum: {of: [n, m], equals: k}"
        self.assertEqual(run(rule, {"n": "2", "m": "3", "k": "5"}), [])
        self.assertEqual(len(run(rule, {"n": "2", "m": "3", "k": "6"})), 1)

    def test_message_names_the_rule_never_the_values(self):
        findings = run("sum: {of: a, equals: total}", {"a": "4817263.59", "total": "9917263.59"})
        text = findings[0].message + findings[0].field
        self.assertNotIn("4817263", text)
        self.assertNotIn("9917263", text)
        self.assertEqual(findings[0].level, "error")


class TestExactArithmetic(unittest.TestCase):
    """Sums run in a local context wide enough that bounded operands never round."""

    SPEC = HEAD.replace("kind: money}", "kind: money, decimals: 20}")

    def total(self, a: str, b: str):
        from forms.rules import _total

        spec = parse_spec(f"{self.SPEC}rules:\n  - sum: {{of: [a, b], equals: total}}\n")
        fill = parse_fill(f"form: rules\nvalues:\n  a: '{a}'\n  b: '{b}'\n")
        return _total(spec, fill, ("a", "b"))

    def test_sum_past_28_digits_is_exact(self):
        from decimal import Decimal

        # 10 integer digits + 20 fractional digits = 30 significant digits
        got = self.total("1234567890.12345678901234", "0.00000000000000000001")
        self.assertEqual(got, Decimal("1234567890.12345678901234000001"))

    def test_sum_context_is_local_and_does_not_leak(self):
        import decimal

        before = decimal.getcontext().prec
        self.total("1.5", "2.5")
        self.assertEqual(decimal.getcontext().prec, before)

    def test_rule_fails_on_a_one_unit_difference_in_the_last_place(self):
        a, b = "1234567890.12345678901234", "0.00000000000000000001"
        spec = parse_spec(f"{self.SPEC}rules:\n  - sum: {{of: [a, b], equals: total}}\n")
        fill = parse_fill(f"form: rules\nvalues:\n  a: '{a}'\n  b: '{b}'\n  total: '{a}'\n")
        self.assertEqual([f.code for f in check_rules(spec, fill)], ["E_RULE"])


class TestDifference(unittest.TestCase):
    def test_a_minus_list_pass_and_fail(self):
        rule = "difference: {a: total, minus: [a], equals: b}"
        self.assertEqual(run(rule, {"total": "10.00", "a": "3.00", "b": "7.00"}), [])
        self.assertEqual(
            [f.code for f in run(rule, {"total": "10.00", "a": "3.00", "b": "6.00"})], ["E_RULE"]
        )

    def test_multiple_subtrahends(self):
        spec_rule = "difference: {a: total, minus: [a, b], equals: total}"
        # total - a - b == total only when a + b == 0
        self.assertEqual(run(spec_rule, {"total": "10.00", "a": "0.00", "b": "0.00"}), [])
        self.assertEqual(len(run(spec_rule, {"total": "10.00", "a": "1.00", "b": "0.00"})), 1)

    def test_missing_target_skips(self):
        self.assertEqual(
            run("difference: {a: total, minus: [a], equals: b}", {"total": "10.00", "a": "3.00"}),
            [],
        )


class TestEquals(unittest.TestCase):
    def test_money_compares_parsed_values(self):
        rule = "equals: {a: a, b: b}"
        self.assertEqual(run(rule, {"a": "1.5", "b": "1.50"}), [])
        self.assertEqual([f.code for f in run(rule, {"a": "1.50", "b": "1.51"})], ["E_RULE"])

    def test_dates_and_text(self):
        self.assertEqual(
            run("equals: {a: d1, b: d2}", {"d1": "2026-01-02", "d2": "2026-01-02"}), []
        )
        self.assertEqual(
            len(run("equals: {a: d1, b: d2}", {"d1": "2026-01-02", "d2": "2026-01-03"})), 1
        )
        self.assertEqual(run("equals: {a: t1, b: t2}", {"t1": "abc", "t2": "abc"}), [])
        self.assertEqual(len(run("equals: {a: t1, b: t2}", {"t1": "abc", "t2": "ABC"})), 1)

    def test_missing_side_skips(self):
        self.assertEqual(run("equals: {a: a, b: b}", {"a": "1.00"}), [])


class TestCount(unittest.TestCase):
    rule = "count: {of: rows, equals: k}"

    def test_row_count_must_equal_the_integer_field(self):
        self.assertEqual(run(self.rule, {"k": "2"}, rows=["1.00", "2.00"]), [])
        self.assertEqual(
            [f.code for f in run(self.rule, {"k": "3"}, rows=["1.00", "2.00"])], ["E_RULE"]
        )

    def test_leading_zero_integer_compares_by_value(self):
        self.assertEqual(run(self.rule, {"k": "02"}, rows=["1.00", "2.00"]), [])

    def test_no_rows_counts_as_zero(self):
        self.assertEqual(run(self.rule, {"k": "0"}), [])
        self.assertEqual(len(run(self.rule, {"k": "1"})), 1)

    def test_message_never_contains_the_row_count(self):
        findings = run(self.rule, {"k": "9"}, rows=["1.00", "2.00", "3.00", "4.00"])
        self.assertEqual(len(findings), 1)
        self.assertNotIn(" 4", " " + findings[0].message)
        self.assertNotIn(4, [v for _, v in findings[0].params])


class TestRequiredIfRule(FormsCase):
    """Rule-level required_if compares per the controlling field's kind."""

    def violations(self, when: str, is_value: str, values: dict[str, str]):
        findings = run(f"required_if: {{field: other, when: {when}, is: '{is_value}'}}", values)
        for f in findings:
            self.assertEqual(f.level, "error")
            self.assertIn(f.code, ("E_MISSING_REQUIRED", "E_RULE"))
        return findings

    def test_checkbox_controller_compares_as_bool(self):
        self.assertEqual(len(self.violations("flag", "yes", {"flag": "TRUE"})), 1)
        self.assertEqual(self.violations("flag", "yes", {"flag": "false"}), [])
        self.assertEqual(self.violations("flag", "yes", {"flag": "TRUE", "other": "x"}), [])
        self.assertEqual(len(self.violations("flag", "no", {"flag": "No"})), 1)

    def test_choice_controller_compares_option_key(self):
        self.assertEqual(len(self.violations("mode", "one", {"mode": "one"})), 1)
        self.assertEqual(self.violations("mode", "one", {"mode": "two"}), [])

    def test_date_controller_compares_the_parsed_date(self):
        self.assertEqual(len(self.violations("day", "2026-01-02", {"day": "2026-01-02"})), 1)
        self.assertEqual(self.violations("day", "2026-01-02", {"day": "2026-01-03"}), [])

    def test_money_controller_compares_decimal_equality(self):
        self.assertEqual(len(self.violations("a", "10", {"a": "10.00"})), 1)
        self.assertEqual(self.violations("a", "10", {"a": "10.01"}), [])

    def test_integer_controller_compares_int_equality(self):
        self.assertEqual(len(self.violations("qty", "7", {"qty": "07"})), 1)
        self.assertEqual(self.violations("qty", "7", {"qty": "8"}), [])

    def test_text_controller_is_an_exact_string_match(self):
        self.assertEqual(len(self.violations("txt", "Abc", {"txt": "Abc"})), 1)
        self.assertEqual(self.violations("txt", "Abc", {"txt": "abc"}), [])

    def test_unset_controller_never_triggers(self):
        self.assertEqual(self.violations("txt", "Abc", {}), [])

    def test_empty_dependent_value_counts_as_missing(self):
        self.assertEqual(len(self.violations("txt", "Abc", {"txt": "Abc", "other": ""})), 1)


if __name__ == "__main__":
    unittest.main()
