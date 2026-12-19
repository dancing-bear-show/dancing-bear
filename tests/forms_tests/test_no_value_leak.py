"""No fill value, fill-derived number, exception text or file name may reach any output.

Values are unique sentinels. Every command is run in text and json, on success and
failure paths, with stdout, stderr, the sidecar and the in-memory Finding objects all
searched for any sentinel or any 4+ character fragment of one.
"""

from __future__ import annotations

import string
import unittest
from pathlib import Path

import pymupdf

from forms.fillfile import load_fill
from forms.preflight import preflight
from forms.readback import validate_post
from forms.report import MESSAGES, Report
from forms.rules import validate_pre
from forms.spec import load_spec
from tests.forms_tests.fixtures_build import Fixture, dump_fill, fill_data, make_attachment
from tests.forms_tests.fixtures_case import (
    CliResult,
    FormsCase,
    leaked,
    patch_used,
    run_forms,
    sentinel,
)
from tests.forms_tests.fixtures_read import mutated_copy, widget_xref

TEXT_SENTINELS = {
    "member_name": sentinel(1),
    "member_id": sentinel(2),
}

BAD_FILLS: dict[str, dict[str, object]] = {
    "invalid date": {"signed_on": sentinel(10)},
    "invalid decimal": {"total": sentinel(11)},
    "invalid integer": {"item_count": sentinel(12)},
    "over-long text": {"member_name": sentinel(13) + "y" * 40},
    "unknown choice": {"relationship": sentinel(14)},
    "bad checkbox": {"agree": sentinel(15)},
    "bad split": {"tax_id": sentinel(16)},
    "non-scalar": {"member_name": [sentinel(17)]},
    "comb too long": {"member_id": sentinel(18) + "9"},
    "unknown key": {"membr_name": sentinel(19)},
    "required_if without value": {"other_plan": "yes", "plan_name": None},
}
BAD_FILL_SENTINELS = [sentinel(n) for n in range(10, 20)]
NUMERIC = "4817263.59"


class LeakCase(FormsCase):
    def assertNoLeak(self, label: str, text: str, sentinels: list[str]) -> None:  # noqa: N802
        self.assertEqual(leaked(text, sentinels), [], f"{label} leaked a fixture value")

    def check(self, label: str, result: CliResult, sentinels: list[str]) -> None:
        self.assertNoLeak(f"{label} stdout", result.out, sentinels)
        self.assertNoLeak(f"{label} stderr", result.err, sentinels)

    def everything(
        self, fx: Fixture, pdf: Path | None = None, *, with_preflight: bool = True
    ) -> list[CliResult]:
        """Every command, both formats, against ``fx`` (preflight reads only the spec, so it can be skipped)."""
        results: list[CliResult] = []
        spec = ("--spec", str(fx.spec))
        for fmt in ("text", "json"):
            if with_preflight:
                results.append(run_forms("preflight", str(fx.spec), "--format", fmt))
            results.append(run_forms("validate", str(fx.fill), *spec, "--format", fmt))
            results.append(run_forms("validate", str(fx.fill), *spec, "--strict", "--format", fmt))
            results.append(
                run_forms("build", str(fx.fill), *spec, "--out", str(fx.out()), "--format", fmt)
            )
            results.append(
                run_forms(
                    "build",
                    str(fx.fill),
                    *spec,
                    "--out",
                    str(fx.out()),
                    "--strict",
                    "--format",
                    fmt,
                )
            )
            if pdf is not None:
                results.append(
                    run_forms("validate", str(fx.fill), str(pdf), *spec, "--format", fmt)
                )
        return results


class TestSuccessPaths(LeakCase):
    def test_a_fully_valid_fill_leaks_nothing_anywhere(self):
        fx = self.fixture("flat", **TEXT_SENTINELS)
        sentinels = list(TEXT_SENTINELS.values())
        results = self.everything(fx, pdf=fx.out())
        self.assertEqual(results[3].rc, 0, results[3].out)  # first build, text format
        for i, result in enumerate(results):
            self.check(f"run {i}", result, sentinels)
        sidecar = Path(f"{fx.out()}.forms.json").read_text(encoding="utf-8")
        self.assertNoLeak("sidecar", sidecar, sentinels)

    def test_the_output_pdf_does_hold_the_values_so_the_search_has_teeth(self):
        fx = self.fixture("flat", **TEXT_SENTINELS)
        self.assertEqual(self.build(fx).rc, 0)
        with pymupdf.open(str(fx.out())) as doc:
            held = " ".join(str(w.field_value) for w in doc[0].widgets())
        self.assertTrue(leaked(held, [TEXT_SENTINELS["member_name"]]))

    def test_attachment_file_names_never_appear(self):
        fx = self.fixture("flat")
        named = sentinel(30)
        make_attachment(fx.root / "receipts" / f"{named}-scan.pdf", tag="n")
        fx.fill.write_text(
            dump_fill(fill_data("flat", attachments=[f"receipts/{named}-scan.pdf"])),
            encoding="utf-8",
        )
        results = self.everything(fx)
        self.assertEqual(results[3].rc, 0, results[3].out)
        for i, result in enumerate(results):
            self.check(f"run {i}", result, [named])
        self.assertNoLeak(
            "sidecar", Path(f"{fx.out()}.forms.json").read_text(encoding="utf-8"), [named]
        )

    def test_missing_attachment_file_name_never_appears(self):
        fx = self.fixture("flat")
        named = sentinel(31)
        fx.fill.write_text(
            dump_fill(fill_data("flat", attachments=[f"receipts/{named}-missing.pdf"])),
            encoding="utf-8",
        )
        for result in self.everything(fx, with_preflight=False):
            self.check("missing attachment", result, [named])
            self.assertEqual(result.rc, 1)
            self.assertIn("E_ATTACHMENT_MISSING", result.out)

    def test_attachment_directory_in_the_path_never_appears(self):
        fx = self.fixture("flat")
        named = sentinel(32)
        make_attachment(fx.root / named / "r.pdf")
        fx.fill.write_text(
            dump_fill(fill_data("flat", attachments=[f"{named}/r.pdf"])), encoding="utf-8"
        )
        for result in self.everything(fx):
            self.check("directory name", result, [named])


class TestFailurePaths(LeakCase):
    def test_every_bad_value_kind_reports_names_only(self):
        for label, overrides in BAD_FILLS.items():
            with self.subTest(label):
                fx = self.fixture("flat", subdir=label.replace(" ", "-"), **overrides)
                for i, result in enumerate(self.everything(fx)):
                    self.check(f"{label} run {i}", result, BAD_FILL_SENTINELS)

    def test_bad_value_runs_do_fail_so_the_scan_covered_error_output(self):
        fx = self.fixture("flat", **BAD_FILLS["invalid date"])
        result = run_forms("validate", str(fx.fill), "--spec", str(fx.spec), "--format", "json")
        self.assertEqual(result.rc, 1)
        self.assertIn("E_BAD_VALUE", result.codes())

    def test_table_cell_values(self):
        rows = [
            {"date": sentinel(20), "amount": sentinel(21)},
            {"date": "2026-01-09", "amount": sentinel(22)},
        ]
        fx = self.fixture("flat", tables={"items": rows})
        sentinels = [sentinel(n) for n in (20, 21, 22)]
        results = self.everything(fx)
        self.assertEqual(results[1].rc, 1)
        for result in results:
            self.check("table cell", result, sentinels)

    def test_rule_failures_print_no_amounts(self):
        fx = self.fixture("flat", total=NUMERIC)
        results = self.everything(fx)
        self.assertIn("E_RULE", "\n".join(r.out for r in results))
        for result in results:
            self.check("rule", result, [NUMERIC])

    def test_required_if_does_not_echo_the_controlling_value(self):
        controlling = sentinel(23)
        fx = self.fixture("flat", member_name=controlling)
        text = fx.spec.read_text(encoding="utf-8")
        old = 'required_if: {when: other_plan, is: "yes"}'
        self.assertIn(old, text)
        fx.spec.write_text(
            text.replace(old, f'required_if: {{when: member_name, is: "{controlling}"}}'),
            encoding="utf-8",
        )
        results = self.everything(fx, with_preflight=False)
        self.assertIn("E_MISSING_REQUIRED", results[0].out)
        self.assertIn("plan_name", results[0].out)
        for result in results:
            self.check("required_if", result, [controlling])

    def test_malformed_yaml_reports_line_and_column_only(self):
        fx = self.fixture("flat")
        fx.fill.write_text(
            f"form: sample-claim\nvalues:\n  member_name: [{sentinel(24)}\n  x: : :\n",
            encoding="utf-8",
        )
        for result in self.everything(fx, with_preflight=False):
            self.check("malformed yaml", result, [sentinel(24)])
            self.assertEqual(result.rc, 1)
            self.assertIn("E_FILL", result.out)

    def test_explicit_yaml_tag_and_bad_form_id(self):
        fx = self.fixture("flat")
        cases = {
            "tag": f"form: sample-claim\nvalues:\n  member_name: !!int {sentinel(25)}\n",
            "form id": f"form: {sentinel(26)}\nvalues: {{}}\n",
            "form id path": f"form: ../../{sentinel(27)}\nvalues: {{}}\n",
        }
        sentinels = [sentinel(n) for n in (25, 26, 27)]
        for label, text in cases.items():
            with self.subTest(label):
                fx.fill.write_text(text, encoding="utf-8")
                for fmt in ("text", "json"):
                    result = run_forms(
                        "validate", str(fx.fill), "--spec", str(fx.spec), "--format", fmt
                    )
                    self.assertEqual(result.rc, 1)
                    self.assertIn("E_FILL", result.out)
                    self.check(label, result, sentinels)

    def test_malformed_spec_never_echoes_its_text(self):
        fx = self.fixture("flat")
        fx.spec.write_text(f"form: [{sentinel(28)}\nfields: : :\n", encoding="utf-8")
        for fmt in ("text", "json"):
            result = run_forms("preflight", str(fx.spec), "--format", fmt)
            self.assertEqual(result.rc, 1)
            self.check("malformed spec", result, [sentinel(28)])

    def test_invalid_spec_value_never_echoes_the_offending_text(self):
        fx = self.fixture("flat")
        bad = fx.spec.read_text(encoding="utf-8").replace("kind: comb", f"kind: {sentinel(29)}", 1)
        fx.spec.write_text(bad, encoding="utf-8")
        result = run_forms("preflight", str(fx.spec), "--format", "json")
        self.assertEqual(result.codes(), ["E_SPEC"])
        self.check("invalid spec", result, [sentinel(29)])


class TestKeyPosition(LeakCase):
    """A mis-indented fill can put a value where a key belongs; keys that are not name-shaped are not echoed."""

    def fill_with_keys(self, fx: Fixture, bad: str) -> None:
        data = fill_data("flat")
        data["values"][bad] = "x"  # e.g. 'values: {John Smith: ...}'
        data["tables"]["items"][0][bad] = "x"
        data["tables"][bad] = [{"date": "2026-01-02"}]
        data[bad] = "x"
        fx.fill.write_text(dump_fill(data), encoding="utf-8")

    def test_a_value_in_key_position_is_never_echoed(self):
        fx = self.fixture("flat")
        bad = f"{sentinel(40)} {sentinel(41)}"  # not name-shaped: has a space
        self.fill_with_keys(fx, bad)
        results = self.everything(fx, with_preflight=False)
        for i, result in enumerate(results):
            self.check(f"key position run {i}", result, [sentinel(40), sentinel(41)])
        out = run_forms("validate", str(fx.fill), "--spec", str(fx.spec), "--format", "json")
        unknown = out.find("W_UNKNOWN_KEY")
        self.assertEqual(len(unknown), 4)  # the keys are still reported, as a fixed placeholder
        self.assertEqual(
            sorted(f["field"] for f in unknown),
            ["(invalid-key)", "(invalid-key)", "(invalid-key)", "items[1].(invalid-key)"],
        )
        self.assertEqual([f["field"] for f in unknown if "closest: none" not in f["message"]], [])

    def test_unquoted_value_under_a_non_name_key_is_not_echoed_in_the_path(self):
        fx = self.fixture("flat")
        bad = f"{sentinel(42)} {sentinel(43)}"
        text = fx.fill.read_text(encoding="utf-8").replace(
            "values:\n", f"values:\n  {bad}: 123\n", 1
        )
        fx.fill.write_text(text, encoding="utf-8")
        result = run_forms("validate", str(fx.fill), "--spec", str(fx.spec), "--format", "json")
        self.assertIn("W_UNQUOTED_VALUE", result.codes())
        self.check("unquoted under key", result, [sentinel(42), sentinel(43)])

    def test_name_shaped_unknown_keys_keep_their_did_you_mean(self):
        fx = self.fixture("flat", membr_name="x")
        result = run_forms("validate", str(fx.fill), "--spec", str(fx.spec), "--format", "json")
        found = result.find("W_UNKNOWN_KEY")
        self.assertEqual([f["field"] for f in found], ["membr_name"])
        self.assertIn("closest: member_name", found[0]["message"])


class TestExceptionText(LeakCase):
    def test_exception_text_becomes_a_type_name(self):
        fx = self.fixture("flat")
        boom = sentinel(40)
        cases = {
            "preflight": (
                ("forms.cli", "preflight", "forms.preflight"),
                RuntimeError(boom),
                ("preflight", str(fx.spec)),
            ),
            "build": (
                ("forms.cli", "build", "forms.build"),
                ValueError(boom),
                ("build", str(fx.fill), "--spec", str(fx.spec), "--out", str(fx.out())),
            ),
            "validate": (
                ("forms.cli", "validate_pre", "forms.rules"),
                KeyError(boom),
                ("validate", str(fx.fill), "--spec", str(fx.spec)),
            ),
        }
        for label, (where, exc, argv) in cases.items():
            for fmt in ("text", "json"):
                with self.subTest(label=label, fmt=fmt), patch_used(*where, side_effect=exc):
                    result = run_forms(*argv, "--format", fmt)
                    self.assertEqual(result.rc, 3, result.out + result.err)
                    self.assertIn("E_INTERNAL", result.out)
                    self.assertIn(type(exc).__name__, result.out)
                    self.check("exception", result, [boom])
                    self.assertNotIn("Traceback", result.err)

    def test_post_exception_during_validate_is_also_contained(self):
        fx = self.fixture("flat")
        self.assertEqual(self.build(fx).rc, 0)
        boom = sentinel(41)
        with patch_used("forms.cli", "validate_post", "forms.readback", side_effect=OSError(boom)):
            result = run_forms(
                "validate", str(fx.fill), str(fx.out()), "--spec", str(fx.spec), "--format", "json"
            )
        self.assertEqual((result.rc, result.codes()), (3, ["E_INTERNAL"]))
        self.check("post exception", result, [boom])

    def test_exception_inside_build_leaves_no_files_and_no_text(self):
        fx = self.fixture("flat")
        boom = sentinel(42)
        before = sorted(p.name for p in fx.root.iterdir())
        with patch_used(
            "forms.build", "validate_post", "forms.readback", side_effect=RuntimeError(boom)
        ):
            result = run_forms(
                "build",
                str(fx.fill),
                "--spec",
                str(fx.spec),
                "--out",
                str(fx.out()),
                "--format",
                "json",
            )
        self.assertEqual(result.rc, 3)
        self.check("build exception", result, [boom])
        self.assertEqual(sorted(p.name for p in fx.root.iterdir()), before)


class TestRenderExceptionText(LeakCase):
    def test_render_failure_after_promotion_prints_a_type_name_only(self):
        fx = self.fixture("flat")
        boom = sentinel(43)
        with patch_used("forms.build", "_render", "forms.build", side_effect=OSError(boom)):
            for fmt in ("text", "json"):
                with self.subTest(fmt=fmt):
                    result = run_forms(
                        "build",
                        str(fx.fill),
                        "--spec",
                        str(fx.spec),
                        "--out",
                        str(fx.out()),
                        "--render-dir",
                        str(fx.root / "png"),
                        "--format",
                        fmt,
                    )
                    self.assertEqual(result.rc, 0, result.out + result.err)
                    self.assertIn("W_RENDER", result.out)
                    self.assertIn("OSError", result.out)
                    self.check("render exception", result, [boom])


class TestPdfStateNeverEchoed(LeakCase):
    """Values already inside a PDF (template defaults, a tampered output) are values too."""

    def test_inspect_and_preflight_over_a_template_that_holds_values(self):
        fx = self.fixture("flat")
        planted = sentinel(50)
        with pymupdf.open(str(fx.pdf)) as doc:
            doc.xref_set_key(widget_xref(fx.pdf, "lastName"), "V", f"({planted})")
            doc.saveIncr()
        for argv in (
            ("inspect", str(fx.pdf)),
            ("inspect", str(fx.pdf), "--format", "json"),
            ("inspect", str(fx.pdf), "--format", "yaml"),
            ("inspect", str(fx.pdf), "--starter-spec"),
            ("preflight", str(fx.spec), "--format", "json"),
        ):
            with self.subTest(argv=argv[:3]):
                self.check("template value", run_forms(*argv), [planted])

    def test_post_findings_never_print_what_was_found_in_the_pdf(self):
        fx = self.fixture("flat")
        self.assertEqual(self.build(fx).rc, 0)
        planted = sentinel(51)
        for name in ("lastName", "3.item_date.2", "7.agree"):
            xref = widget_xref(fx.out(), name)
            key, value = ("AS", f"/{planted}") if name == "7.agree" else ("V", f"({planted})")
            bad = mutated_copy(
                fx.out(),
                fx.root / "bad.pdf",
                lambda d, x=xref, k=key, v=value: d.xref_set_key(x, k, v),
            )
            for fmt in ("text", "json"):
                with self.subTest(field=name, fmt=fmt):
                    result = run_forms(
                        "validate", str(fx.fill), str(bad), "--spec", str(fx.spec), "--format", fmt
                    )
                    self.assertEqual(result.rc, 1)
                    self.check(name, result, [planted])


class TestMessageRegistry(LeakCase):
    """Every emitted message is its code's template rendered with typed, non-fill parameters."""

    def collect(self) -> list[Report]:
        reports: list[Report] = []
        for label, overrides in BAD_FILLS.items():
            fx = self.fixture("flat", subdir="reg-" + label.replace(" ", "-"), **overrides)
            spec = load_spec(fx.spec)
            reports.append(preflight(spec))
            reports.append(validate_pre(spec, load_fill(fx.fill)))
        rule = self.fixture("flat", subdir="reg-rule", total=NUMERIC)
        reports.append(validate_pre(load_spec(rule.spec), load_fill(rule.fill)))
        good = self.fixture("flat", subdir="reg-good")
        self.assertEqual(self.build(good).rc, 0)
        xref = widget_xref(good.out(), "lastName")
        pdf = mutated_copy(
            good.out(), good.root / "bad.pdf", lambda d: d.xref_set_key(xref, "V", "(zz)")
        )
        reports.append(validate_post(load_spec(good.spec), load_fill(good.fill), str(pdf)))
        for name in ("zero", "xfa", "swapped", "shared"):
            reports.append(preflight(load_spec(self.fixture(name).spec)))
        return reports

    def test_every_message_is_its_template_with_its_params(self):
        findings = [f for r in self.collect() for f in r.findings]
        self.assertGreater(len(findings), 10)
        for f in findings:
            with self.subTest(code=f.code, field=f.field):
                self.assertIn(f.code, MESSAGES)
                self.assertEqual(f.message, MESSAGES[f.code].format(**dict(f.params)))

    def test_params_are_numbers_or_names_never_fill_values(self):
        sentinels = list(BAD_FILL_SENTINELS) + [NUMERIC]
        for f in (f for r in self.collect() for f in r.findings):
            for key, value in f.params:
                with self.subTest(code=f.code, param=key):
                    self.assertIsInstance(value, int | float | str)
                    self.assertEqual(leaked(str(value), sentinels), [])

    def test_no_fill_derived_number_is_a_param(self):
        rows = [{"date": f"2026-01-0{i + 1}", "amount": "1.00"} for i in range(8)]
        fx = self.fixture("flat", tables={"items": rows}, member_name="y" * 31)
        report = validate_pre(load_spec(fx.spec), load_fill(fx.fill))
        self.assertLessEqual({"E_TOO_MANY_ROWS", "E_BAD_VALUE"}, {f.code for f in report.findings})
        for f in report.findings:
            values = [v for _, v in f.params]
            self.assertNotIn(8, values, f.code)  # row count
            self.assertNotIn(31, values, f.code)  # value length
            self.assertNotIn("8", f.message.split(), f.code)

    def test_row_overflow_message_names_the_slot_count_only(self):
        rows = [{"date": f"2026-01-0{i + 1}", "amount": "1.00"} for i in range(8)]
        fx = self.fixture("flat", tables={"items": rows})
        found = run_forms(
            "validate", str(fx.fill), "--spec", str(fx.spec), "--format", "json"
        ).find("E_TOO_MANY_ROWS")
        self.assertEqual([f["field"] for f in found], ["items"])
        self.assertIn("3", found[0]["message"])
        self.assertNotIn("8", found[0]["message"])

    def test_templates_have_no_value_shaped_placeholder(self):
        banned = {
            "value",
            "values",
            "text",
            "raw",
            "repr",
            "exc",
            "error",
            "path",
            "file",
            "filename",
            "row_count",
            "length",
        }
        for code, template in MESSAGES.items():
            names = {f for _, f, _, _ in string.Formatter().parse(template) if f}
            with self.subTest(code=code):
                self.assertEqual(names & banned, set())


if __name__ == "__main__":
    unittest.main()
