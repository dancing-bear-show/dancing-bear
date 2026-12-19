"""fillfile.py: str-only loading, explicit tags, form id validation, repr."""

from __future__ import annotations

import os
import unittest

from forms.fillfile import FillFile, load_fill, parse_fill
from forms.rules import validate_pre
from forms.spec import parse_spec
from forms.spec_model import SpecError
from tests.forms_tests.fixtures_case import FormsCase, sentinel

SPEC = f"""\
form: demo
template: {{path: t.pdf, sha256: {"0" * 64}}}
fields:
  k: {{pdf: k, kind: text}}
  req: {{pdf: req, kind: text, required: true}}
tables:
  rows:
    slots: 3
    row:
      amt: {{pdf: "a{{n}}", kind: text}}
"""

# plain (unquoted) scalars that YAML 1.1 would type as something other than str
COERCION_CASES = {
    "octal-looking id": "01234567",
    "underscored int": "123_456",
    "sexagesimal": "1:20",
    "bool word": "no",
    "null word": "null",
    "date": "2026-01-02",
    "float": "1200.50",
}


def fill_text(value_line: str) -> str:
    return f"form: demo\nvalues:\n  req: present\n  {value_line}\n"


class TestStrLoader(unittest.TestCase):
    def test_every_coercion_case_is_kept_as_its_exact_source_text(self):
        for label, source in COERCION_CASES.items():
            with self.subTest(label):
                fill = parse_fill(fill_text(f"k: {source}"))
                self.assertEqual(fill.values["k"], source)
                self.assertIsInstance(fill.values["k"], str)

    def test_every_coercion_case_is_recorded_as_unquoted(self):
        for label, source in COERCION_CASES.items():
            with self.subTest(label):
                fill = parse_fill(fill_text(f"k: {source}"))
                self.assertIn("values.k", fill.unquoted)

    def test_quoted_scalars_are_not_recorded(self):
        for label, source in COERCION_CASES.items():
            with self.subTest(label):
                fill = parse_fill(fill_text(f"k: '{source}'"))
                self.assertEqual(fill.values["k"], source)
                self.assertEqual(fill.unquoted, [])

    def test_plain_words_are_strings_without_a_record(self):
        fill = parse_fill(fill_text("k: Testperson"))
        self.assertEqual((fill.values["k"], fill.unquoted), ("Testperson", []))

    def test_table_cells_load_as_strings_and_are_recorded_with_their_row(self):
        text = "form: demo\ntables:\n  rows:\n    - {amt: 1200.50}\n    - {amt: '7'}\n"
        fill = parse_fill(text)
        self.assertEqual(fill.tables["rows"], [{"amt": "1200.50"}, {"amt": "7"}])
        recorded = [
            p for p in fill.unquoted if p.startswith("tables.rows[") and p.endswith("].amt")
        ]
        self.assertEqual(len(recorded), 1)

    def test_empty_value_loads_as_empty_string(self):
        self.assertEqual(parse_fill(fill_text("k:")).values["k"], "")
        self.assertEqual(parse_fill(fill_text("k: ''")).values["k"], "")

    def test_non_scalar_values_are_kept_as_loaded(self):
        fill = parse_fill(fill_text("k: [a, b]"))
        self.assertEqual(fill.values["k"], ["a", "b"])

    def test_explicit_tags_are_fill_errors(self):
        for tag in ("!!int 5", "!!float 1.5", "!!bool true", "!!timestamp 2026-01-02"):
            with self.subTest(tag=tag):
                with self.assertRaises(SpecError) as ctx:
                    parse_fill(fill_text(f"k: {tag}"))
                self.assertEqual(ctx.exception.code, "E_FILL")

    def test_explicit_str_tag_is_also_refused(self):
        with self.assertRaises(SpecError) as ctx:
            parse_fill(fill_text("k: !!str abc"))
        self.assertEqual(ctx.exception.code, "E_FILL")


class TestFormId(unittest.TestCase):
    def test_valid_ids(self):
        for form in ("demo", "a-b_c9", "0"):
            with self.subTest(form=form):
                self.assertEqual(parse_fill(f"form: '{form}'\n").form, form)

    def test_bad_ids_are_fill_errors(self):
        for form in ("../../x", "Demo", "a b", "a/b", "", "a.b"):
            with self.subTest(form=form):
                with self.assertRaises(SpecError) as ctx:
                    parse_fill(f"form: '{form}'\n")
                self.assertEqual(ctx.exception.code, "E_FILL")

    def test_missing_form_is_a_fill_error(self):
        with self.assertRaises(SpecError) as ctx:
            parse_fill("values: {k: v}\n")
        self.assertEqual(ctx.exception.code, "E_FILL")

    def test_numeric_form_id_is_read_as_text(self):
        self.assertEqual(parse_fill("form: 0123\n").form, "0123")


class TestMalformed(unittest.TestCase):
    def test_syntax_error_has_line_and_column_and_no_source_text(self):
        with self.assertRaises(SpecError) as ctx:
            parse_fill(f"form: demo\nvalues:\n  k: [{sentinel(1)}\n  x: : :\n")
        error = ctx.exception
        self.assertEqual(error.code, "E_FILL")
        self.assertEqual(sorted(error.params), ["column", "line"])
        self.assertIsInstance(error.params["line"], int)
        self.assertNotIn(sentinel(1)[:5], str(error))

    def test_top_level_must_be_a_mapping(self):
        for text in ("- a\n- b\n", "just text\n"):
            with self.subTest(text=text):
                with self.assertRaises(SpecError) as ctx:
                    parse_fill(text)
                self.assertEqual(ctx.exception.code, "E_FILL")

    def test_sections_must_have_the_right_shape(self):
        for text in (
            "form: demo\nvalues: [a]\n",
            "form: demo\ntables: {rows: notalist}\n",
            "form: demo\ntables: {rows: [notamapping]}\n",
            "form: demo\nattachments: notalist\n",
        ):
            with self.subTest(text=text):
                with self.assertRaises(SpecError) as ctx:
                    parse_fill(text)
                self.assertEqual(ctx.exception.code, "E_FILL")


class TestFillFileObject(FormsCase):
    def test_unknown_top_level_keys_are_collected(self):
        fill = parse_fill("form: demo\nvalues: {}\nbogus: 1\nextra: 2\n")
        self.assertEqual(sorted(fill.extra_keys), ["bogus", "extra"])

    def test_known_keys_are_not_extra(self):
        fill = parse_fill("form: demo\nvalues: {}\ntables: {}\nattachments: []\n")
        self.assertEqual(fill.extra_keys, [])

    def test_attachment_paths_resolve_against_base_dir(self):
        absolute = os.path.join(self.tmpdir, "abs.pdf")
        fill = parse_fill(
            f"form: demo\nattachments:\n  - rel/one.pdf\n  - {absolute}\n", base_dir="/base/dir"
        )
        self.assertEqual(fill.attachment_paths(), ["/base/dir/rel/one.pdf", absolute])
        self.assertEqual(fill.attachments, ["rel/one.pdf", absolute])

    def test_repr_never_shows_values(self):
        text = f"form: demo\nvalues:\n  k: {sentinel(2)}\ntables:\n  rows:\n    - {{amt: {sentinel(3)}}}\n"
        fill = parse_fill(text)
        shown = repr(fill)
        self.assertEqual(shown, "FillFile(form=demo, 1 values, 1 table rows)")
        self.assertNotIn(sentinel(2), shown)
        self.assertNotIn(sentinel(3), shown)

    def test_load_fill_reads_a_file_and_records_its_location(self):
        path = os.path.join(self.tmpdir, "demo.fill.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("form: demo\nvalues:\n  k: v\n")
        fill = load_fill(path)
        self.assertIsInstance(fill, FillFile)
        self.assertEqual((fill.base_dir, fill.source_path), (self.tmpdir, path))

    def test_load_fill_malformed_file_is_a_fill_error(self):
        path = os.path.join(self.tmpdir, "bad.fill.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("form: [unclosed\n")
        with self.assertRaises(SpecError) as ctx:
            load_fill(path)
        self.assertEqual(ctx.exception.code, "E_FILL")


class TestPreReportsUnquoted(unittest.TestCase):
    """One PRE test per YAML 1.1 coercion case: kept verbatim and reported W_UNQUOTED_VALUE."""

    spec = parse_spec(SPEC)

    def report(self, value_line: str):
        return validate_pre(self.spec, parse_fill(fill_text(value_line)))

    def test_each_coercion_case_warns_and_is_not_an_error(self):
        for label, source in COERCION_CASES.items():
            with self.subTest(label):
                report = self.report(f"k: {source}")
                warned = [f for f in report.findings if f.code == "W_UNQUOTED_VALUE"]
                self.assertEqual([f.field for f in warned], ["k"])
                self.assertEqual(warned[0].level, "warn")
                self.assertEqual(report.exit_code(), 0)
                self.assertEqual(report.exit_code(strict=True), 1)

    def test_quoted_cases_are_clean(self):
        for label, source in COERCION_CASES.items():
            with self.subTest(label):
                report = self.report(f"k: '{source}'")
                self.assertEqual(report.findings, [])

    def test_table_cell_warning_names_the_cell(self):
        text = "form: demo\nvalues: {req: present}\ntables:\n  rows:\n    - {amt: 1200.50}\n"
        report = validate_pre(self.spec, parse_fill(text))
        fields = [f.field for f in report.findings if f.code == "W_UNQUOTED_VALUE"]
        self.assertEqual(fields, ["rows[1].amt"])

    def test_empty_value_counts_as_missing_for_a_required_field(self):
        for line in ("req:", "req: ''"):
            with self.subTest(line=line):
                report = validate_pre(self.spec, parse_fill(f"form: demo\nvalues:\n  {line}\n"))
                self.assertEqual(
                    [f.field for f in report.findings if f.code == "E_MISSING_REQUIRED"], ["req"]
                )

    def test_absent_required_field_is_missing_and_present_one_is_not(self):
        missing = validate_pre(self.spec, parse_fill("form: demo\nvalues: {k: v}\n"))
        self.assertIn("E_MISSING_REQUIRED", [f.code for f in missing.findings])
        present = validate_pre(self.spec, parse_fill("form: demo\nvalues: {k: v, req: x}\n"))
        self.assertNotIn("E_MISSING_REQUIRED", [f.code for f in present.findings])


if __name__ == "__main__":
    unittest.main()
