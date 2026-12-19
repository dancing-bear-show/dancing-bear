"""inspect.py and `forms inspect`: structure listing, starter specs, no values."""

from __future__ import annotations

import dataclasses
import json
import os
import unittest
from typing import cast

from core.fileutil import file_sha256
from forms.inspect import FieldInfo, has_xfa, list_fields, starter_spec, unique_suffix
from forms.preflight import preflight
from forms.spec import dump_spec, parse_spec
from forms.spec_model import FormSpec
from tests.forms_tests.fixtures_case import FormsCase, run_forms, sentinel
from tests.forms_tests.fixtures_defs import FIXTURE_NAMES
from tests.forms_tests.fixtures_read import cap_text_maxlen, rewrite_template, widget_xref

# Exact non-info codes a fixture's starter spec leaves behind (never W_NO_MAX_LEN/E_OVERFLOW).
STARTER_CODES = {
    "comb": set(),
    "flat": {"W_NO_LABEL"},
    "option": {"W_NO_LABEL"},
    "radio": {"W_NO_LABEL"},
    "shared": {"W_NO_LABEL"},
    "stride": set(),
    "swapped": {"W_NO_LABEL"},
    "xfa": {"W_XFA"},
}


def names_in(obj) -> list[str]:
    """Every value stored under a ``name`` key, whatever the output nesting."""
    found: list[str] = []
    if isinstance(obj, dict):
        if isinstance(obj.get("name"), str):
            found.append(obj["name"])
        for value in obj.values():
            found += names_in(value)
    elif isinstance(obj, list):
        for value in obj:
            found += names_in(value)
    return found


class TestListFields(FormsCase):
    def setUp(self) -> None:
        super().setUp()
        self.flat = self.fixture("flat")
        self.infos = {i.name: i for i in list_fields(self.flat.pdf)}

    def test_every_widget_is_listed_once(self):
        listed = list_fields(self.flat.pdf)
        self.assertEqual(len(listed), 30)
        self.assertEqual(len({i.xref for i in listed}), 30)

    def test_text_widget_structure(self):
        info = self.infos["lastName"]
        self.assertEqual(
            (info.type, info.on_states, info.max_len, info.comb, info.page),
            ("text", (), None, False, 1),
        )
        self.assertAlmostEqual(info.width, 300, places=1)
        self.assertEqual(info.short, "lastName")

    def test_dotted_flat_names_keep_their_dots_and_short_is_the_last_segment(self):
        info = self.infos["3.total_claimed.5"]
        self.assertEqual((info.name, info.short), ("3.total_claimed.5", "5"))

    def test_comb_widget(self):
        info = self.infos["certNumber"]
        self.assertEqual((info.comb, info.max_len), (True, 8))

    def test_checkbox_and_radio_on_states(self):
        self.assertEqual(
            (self.infos["7.agree"].type, self.infos["7.agree"].on_states), ("checkbox", ("Yes",))
        )
        radios = [i for i in list_fields(self.flat.pdf) if i.name == "2.relationship"]
        self.assertEqual([r.type for r in radios], ["radio", "radio"])
        self.assertEqual(sorted(r.on_states for r in radios), [("Choice1",), ("Choice2",)])

    def test_button_type(self):
        self.assertEqual(self.infos["ClearData"].type, "button")

    def test_rect_is_consistent_with_width(self):
        info = self.infos["lastName"]
        self.assertAlmostEqual(info.rect[2] - info.rect[0], info.width, places=3)

    def test_page_numbers_are_one_based(self):
        xfa = self.fixture("xfa")
        pages = {i.name.split(".")[1]: i.page for i in list_fields(xfa.pdf)}
        self.assertEqual(pages, {"Page1[0]": 1, "Page2[0]": 2})

    def test_xfa_names_and_short(self):
        xfa = self.fixture("xfa")
        listed = list_fields(xfa.pdf)
        self.assertEqual(len(listed), 3)
        self.assertEqual({i.short for i in listed}, {"f1_14[0]", "f1_15[0]"})

    def test_field_info_has_no_value_attribute(self):
        names = {f.name for f in dataclasses.fields(FieldInfo)}
        self.assertEqual(
            names,
            {
                "name",
                "short",
                "type",
                "on_states",
                "max_len",
                "comb",
                "width",
                "page",
                "xref",
                "rect",
                "font_size",
            },
        )

    def test_zero_widget_pdf_lists_nothing(self):
        self.assertEqual(list_fields(self.fixture("zero").pdf), [])

    def test_missing_file_and_non_pdf(self):
        with self.assertRaises(FileNotFoundError):
            list_fields(os.path.join(self.tmpdir, "nope.pdf"))
        bad = os.path.join(self.tmpdir, "bad.pdf")
        with open(bad, "wb") as handle:
            handle.write(b"this is not a pdf at all")
        with self.assertRaises(ValueError):
            list_fields(bad)

    def test_has_xfa(self):
        import pymupdf

        with pymupdf.open(str(self.fixture("xfa").pdf)) as doc:
            self.assertTrue(has_xfa(doc))
        with pymupdf.open(str(self.flat.pdf)) as doc:
            self.assertFalse(has_xfa(doc))


class TestUniqueSuffix(unittest.TestCase):
    names = [
        "topmostSubform[0].Page1[0].f1_14[0]",
        "topmostSubform[0].Page2[0].f1_14[0]",
        "topmostSubform[0].Page1[0].f1_15[0]",
        "plain",
    ]

    def test_shortest_unique_trailing_suffix(self):
        self.assertEqual(unique_suffix(self.names[0], self.names), "Page1[0].f1_14[0]")
        self.assertEqual(unique_suffix(self.names[1], self.names), "Page2[0].f1_14[0]")
        self.assertEqual(unique_suffix(self.names[2], self.names), "f1_15[0]")
        self.assertEqual(unique_suffix("plain", self.names), "plain")

    def test_suffix_always_resolves_to_exactly_one_name(self):
        for name in self.names:
            suffix = unique_suffix(name, self.names)
            matches = [n for n in self.names if n == suffix or n.endswith("." + suffix)]
            self.assertEqual(matches, [name])


class TestStarterSpec(FormsCase):
    def test_starter_spec_of_every_fixture_passes_preflight(self):
        for name in FIXTURE_NAMES:
            if name == "zero":
                continue
            with self.subTest(name=name):
                fx = self.fixture(name)
                infos = list_fields(fx.pdf)
                draft = starter_spec(infos, str(fx.pdf), file_sha256(fx.pdf), "starter-test")
                spec = parse_spec(dump_spec(draft), source_path=str(fx.root / "starter.yaml"))
                report = preflight(spec, template_path=str(fx.pdf))
                self.assertEqual([f.code for f in report.errors()], [])
                codes = {f.code for f in report.findings if f.level != "info"}
                self.assertEqual(codes, STARTER_CODES[name])

    def test_starter_max_len_is_the_largest_that_fits(self):
        for name in FIXTURE_NAMES:
            if name == "zero":
                continue
            with self.subTest(name=name):
                fx = self.fixture(name)
                infos = list_fields(fx.pdf)
                draft = starter_spec(infos, str(fx.pdf), file_sha256(fx.pdf), "starter-test")
                spec = parse_spec(dump_spec(draft), source_path=str(fx.root / "starter.yaml"))
                for key, field in spec.fields.items():
                    if field.kind != "text":
                        continue
                    self.assertIsNotNone(field.max_len, key)
                    bigger = dataclasses.replace(field, max_len=field.max_len + 1)
                    trial = cast(
                        FormSpec, dataclasses.replace(spec, fields={**spec.fields, key: bigger})
                    )
                    report = preflight(trial, template_path=str(fx.pdf))
                    overflow = [f.field for f in report.findings if f.code == "E_OVERFLOW"]
                    self.assertEqual(overflow, [key])

    def test_every_widget_is_mapped_by_a_unique_logical_name(self):
        fx = self.fixture("xfa")
        spec = starter_spec(list_fields(fx.pdf), str(fx.pdf), file_sha256(fx.pdf), "starter-test")
        self.assertEqual(len(spec.fields), 3)
        self.assertEqual(len({f.pdf for f in spec.fields.values()}), 3)

    def test_match_short_only_when_names_carry_an_index(self):
        short = self.fixture("xfa")
        full = self.fixture("flat")
        self.assertEqual(
            starter_spec(list_fields(short.pdf), str(short.pdf), "0" * 64, "s").match, "short"
        )
        self.assertEqual(
            starter_spec(list_fields(full.pdf), str(full.pdf), "0" * 64, "s").match, "full"
        )

    def test_pdf_values_are_the_shortest_unique_suffixes(self):
        fx = self.fixture("xfa")
        spec = starter_spec(list_fields(fx.pdf), str(fx.pdf), "0" * 64, "s")
        self.assertEqual(
            sorted(f.pdf for f in spec.fields.values()),
            ["Page1[0].f1_14[0]", "Page2[0].f1_14[0]", "f1_15[0]"],
        )

    def test_kinds_follow_widget_types(self):
        fx = self.fixture("flat")
        spec = starter_spec(list_fields(fx.pdf), str(fx.pdf), "0" * 64, "s")
        by_pdf = {f.pdf: f for f in spec.fields.values()}
        self.assertEqual(by_pdf["lastName"].kind, "text")
        self.assertEqual((by_pdf["certNumber"].kind, by_pdf["certNumber"].length), ("comb", 8))
        self.assertEqual(by_pdf["7.agree"].kind, "checkbox")
        self.assertEqual(by_pdf["2.relationship"].kind, "choice")

    def test_starter_max_len_never_exceeds_the_widget_maxlen(self):
        """lastName is 300 pt wide, so the fit alone allows far more than 12."""
        fx = self.fixture("flat")
        wide = starter_spec(list_fields(fx.pdf), str(fx.pdf), "0" * 64, "s")
        by_pdf = {f.pdf: f for f in wide.fields.values()}
        self.assertGreater(by_pdf["lastName"].max_len, 12)
        rewrite_template(fx, cap_text_maxlen("lastName", 12))
        capped = starter_spec(list_fields(fx.pdf), str(fx.pdf), "0" * 64, "s")
        by_pdf = {f.pdf: f for f in capped.fields.values()}
        self.assertEqual(by_pdf["lastName"].max_len, 12)

    def test_template_sha_is_filled_in(self):
        fx = self.fixture("comb")
        spec = starter_spec(list_fields(fx.pdf), str(fx.pdf), file_sha256(fx.pdf), "s")
        self.assertEqual(spec.template_sha256, file_sha256(fx.pdf))


class TestInspectCli(FormsCase):
    def setUp(self) -> None:
        super().setUp()
        self.flat = self.fixture("flat")

    def test_text_json_and_yaml_list_every_widget(self):
        import yaml

        want = {i.name for i in list_fields(self.flat.pdf)}
        text = run_forms("inspect", str(self.flat.pdf))
        self.assertEqual(text.rc, 0)
        for name in want:
            self.assertIn(name, text.out)
        as_json = run_forms("inspect", str(self.flat.pdf), "--format", "json")
        self.assertEqual(as_json.rc, 0)
        self.assertEqual(set(names_in(json.loads(as_json.out))), want)
        as_yaml = run_forms("inspect", str(self.flat.pdf), "--format", "yaml")
        self.assertEqual(as_yaml.rc, 0)
        self.assertEqual(set(names_in(yaml.safe_load(as_yaml.out))), want)

    def test_zero_widget_pdf_says_so_and_points_at_inject(self):
        zero = self.fixture("zero")
        result = run_forms("inspect", str(zero.pdf))
        self.assertEqual(result.rc, 0)
        self.assertIn("0 widgets", result.out)
        self.assertIn("inject:", result.out)

    def test_missing_pdf_fails_without_a_traceback(self):
        result = run_forms("inspect", os.path.join(self.tmpdir, "nope.pdf"), "--format", "json")
        self.assertNotEqual(result.rc, 0)
        self.assertNotIn("Traceback", result.err)

    def test_starter_spec_prints_to_stdout_without_out_dir(self):
        before = set(os.listdir(self.flat.root))
        result = run_forms("inspect", str(self.flat.pdf), "--starter-spec")
        self.assertEqual(result.rc, 0)
        spec = parse_spec(result.out)
        mapped = {f.pdf for f in spec.fields.values()}
        self.assertIn("lastName", mapped)
        self.assertIn("3.total_claimed.5", mapped)
        self.assertEqual(set(os.listdir(self.flat.root)), before)

    def test_starter_spec_out_dir_writes_exactly_one_spec_file(self):
        out_dir = os.path.join(self.tmpdir, "drafts")
        result = run_forms("inspect", str(self.flat.pdf), "--starter-spec", "--out-dir", out_dir)
        self.assertEqual(result.rc, 0)
        written = os.listdir(out_dir)
        self.assertEqual(len(written), 1)
        self.assertTrue(written[0].endswith(".yaml"))
        with open(os.path.join(out_dir, written[0]), encoding="utf-8") as handle:
            parse_spec(handle.read())

    def starter_path(self, out_dir: str) -> str:
        return os.path.join(out_dir, os.listdir(out_dir)[0])

    def test_starter_spec_refuses_to_overwrite_an_existing_file(self):
        """Neuter: the O_EXCL branch of cli._write_starter."""
        out_dir = os.path.join(self.tmpdir, "drafts")
        argv = ("inspect", str(self.flat.pdf), "--starter-spec", "--out-dir", out_dir)
        self.assertEqual(run_forms(*argv).rc, 0)
        path = self.starter_path(out_dir)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("hand edited\n")
        result = run_forms(*argv)
        self.assertEqual(result.rc, 2, result.out + result.err)
        self.assertIn(path, result.err + result.out)
        self.assertIn("--force", result.err + result.out)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "hand edited\n")

    def test_starter_spec_force_overwrites(self):
        out_dir = os.path.join(self.tmpdir, "drafts")
        argv = ("inspect", str(self.flat.pdf), "--starter-spec", "--out-dir", out_dir)
        self.assertEqual(run_forms(*argv).rc, 0)
        path = self.starter_path(out_dir)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x" * 5000)  # longer than the spec: truncation must apply
        self.assertEqual(run_forms(*argv, "--force").rc, 0)
        with open(path, encoding="utf-8") as handle:
            parse_spec(handle.read())

    def test_starter_spec_never_writes_through_a_symlink(self):
        out_dir = os.path.join(self.tmpdir, "drafts")
        argv = ("inspect", str(self.flat.pdf), "--starter-spec", "--out-dir", out_dir)
        self.assertEqual(run_forms(*argv).rc, 0)
        path = self.starter_path(out_dir)
        victim = os.path.join(self.tmpdir, "victim.txt")
        with open(victim, "w", encoding="utf-8") as handle:
            handle.write("untouched")
        os.remove(path)
        os.symlink(victim, path)
        for extra in ((), ("--force",)):
            with self.subTest(extra=extra):
                self.assertEqual(run_forms(*argv, *extra).rc, 2)
                with open(victim, encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), "untouched")

    def test_force_requires_out_dir(self):
        result = run_forms("inspect", str(self.flat.pdf), "--starter-spec", "--force")
        self.assertEqual(result.rc, 2)

    def test_inspect_writes_nothing_without_starter_spec(self):
        before = set(os.listdir(self.flat.root))
        run_forms("inspect", str(self.flat.pdf))
        self.assertEqual(set(os.listdir(self.flat.root)), before)

    def test_existing_values_are_never_printed(self):
        import pymupdf

        planted = sentinel(1)
        with pymupdf.open(str(self.flat.pdf)) as doc:
            doc.xref_set_key(widget_xref(self.flat.pdf, "lastName"), "V", f"({planted})")
            doc.saveIncr()
        for argv in (
            ("inspect", str(self.flat.pdf)),
            ("inspect", str(self.flat.pdf), "--format", "json"),
            ("inspect", str(self.flat.pdf), "--format", "yaml"),
            ("inspect", str(self.flat.pdf), "--starter-spec"),
        ):
            with self.subTest(argv=argv[2:]):
                result = run_forms(*argv)
                self.assertEqual(result.rc, 0)
                self.assertNotIn(planted[:5], result.out + result.err)


if __name__ == "__main__":
    unittest.main()
