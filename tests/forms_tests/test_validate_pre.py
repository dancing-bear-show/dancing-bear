"""validate PRE (fill <-> spec): every PRE code, discovery and form-id handling."""

from __future__ import annotations

import os
import shutil
import unittest
import unittest.mock as mock
from pathlib import Path

from forms.fillfile import load_fill
from forms.report import Report
from forms.rules import validate_pre
from forms.spec import load_spec
from tests.forms_tests.fixtures_build import Fixture, dump_fill, fill_data, make_attachment
from tests.forms_tests.fixtures_case import FormsCase, run_forms, sentinel


class PreCase(FormsCase):
    def pre(self, fx: Fixture, **overrides) -> Report:
        fx.fill.write_text(dump_fill(fill_data(fx.name, **overrides)), encoding="utf-8")
        return validate_pre(load_spec(fx.spec), load_fill(fx.fill))

    def only(self, report: Report, code: str):
        return [f for f in report.findings if f.code == code]


class TestHappyPath(PreCase):
    def test_worked_example_passes_strict_with_no_findings(self):
        fx = self.fixture("flat")
        report = self.pre(fx)
        self.assertEqual(report.findings, [])
        self.assertEqual(report.exit_code(strict=True), 0)

    def test_every_fixture_default_fill_is_clean(self):
        for name in ("xfa", "comb", "radio", "swapped", "stride", "option", "shared"):
            with self.subTest(name=name):
                self.assertEqual(self.pre(self.fixture(name)).findings, [])


class TestRequired(PreCase):
    def test_missing_required_field(self):
        report = self.pre(self.fixture("flat"), member_name=None)
        found = self.only(report, "E_MISSING_REQUIRED")
        self.assertEqual([(f.field, f.level) for f in found], [("member_name", "error")])

    def test_empty_value_counts_as_missing(self):
        report = self.pre(self.fixture("flat"), member_name="")
        self.assertEqual(
            [f.field for f in self.only(report, "E_MISSING_REQUIRED")], ["member_name"]
        )

    def test_required_if_triggers_only_when_the_controller_matches(self):
        fx = self.fixture("flat")
        triggered = self.pre(fx, other_plan="yes")
        self.assertEqual(
            [f.field for f in self.only(triggered, "E_MISSING_REQUIRED")], ["plan_name"]
        )
        satisfied = self.pre(fx, other_plan="yes", plan_name="Acme")
        self.assertEqual(self.only(satisfied, "E_MISSING_REQUIRED"), [])
        not_triggered = self.pre(fx, other_plan="no")
        self.assertEqual(self.only(not_triggered, "E_MISSING_REQUIRED"), [])

    def test_required_choice(self):
        report = self.pre(self.fixture("flat"), other_plan=None)
        self.assertEqual([f.field for f in self.only(report, "E_MISSING_REQUIRED")], ["other_plan"])

    def test_min_rows(self):
        report = self.pre(self.fixture("flat"), tables={"items": []}, item_count="0", total=None)
        fields = [f.field for f in self.only(report, "E_MISSING_REQUIRED")]
        self.assertTrue(any(name.startswith("items") for name in fields), fields)

    def test_required_cell_inside_a_row(self):
        rows = [{"date": "2026-01-02", "amount": "400.25"}, {"date": "2026-01-09"}]
        report = self.pre(self.fixture("flat"), tables={"items": rows})
        self.assertIn("items[2].amount", [f.field for f in self.only(report, "E_MISSING_REQUIRED")])


class TestBadValue(PreCase):
    def test_each_kind_reports_its_field(self):
        cases = {
            "signed_on": "2026-02-30",
            "total": "12.345",
            "item_count": "x",
            "tax_id": "12-3",
            "member_id": "AB1234567",
            "member_name": "x" * 31,
            "relationship": "cousin",
            "agree": "maybe",
            "claimant_dob": "1990-13-01",
            "refund": "12.345",
            "balance": "1.234",
        }
        for name, bad in cases.items():
            with self.subTest(field=name):
                report = self.pre(self.fixture("flat"), **{name: bad})
                self.assertIn(name, [f.field for f in self.only(report, "E_BAD_VALUE")])

    def test_oversized_money_is_a_bad_value_naming_the_field_not_an_internal_error(self):
        # 29+ digits used to escape as decimal.InvalidOperation (E_INTERNAL, no field)
        fx = self.fixture("flat")
        for name in ("total", "refund", "balance"):
            with self.subTest(field=name):
                report = self.pre(fx, **{name: "1" * 30})
                bad = self.only(report, "E_BAD_VALUE")
                self.assertIn(name, [f.field for f in bad])
                self.assertNotIn("1" * 8, " ".join(f.message for f in bad))

    def test_oversized_money_through_the_cli_exits_one_not_three(self):
        fx = self.fixture("flat")
        fx.fill.write_text(dump_fill(fill_data("flat", total="1" * 30)), encoding="utf-8")
        result = self.validate(fx, "--format", "json")
        self.assertEqual(result.rc, 1, result.out)
        self.assertIn("total", [f["field"] for f in result.find("E_BAD_VALUE")])
        self.assertNotIn("E_INTERNAL", result.codes())

    def test_boundary_values_are_accepted(self):
        report = self.pre(
            self.fixture("flat"), member_name="x" * 30, member_id="AB12345", signed_on="2028-02-29"
        )
        self.assertEqual(self.only(report, "E_BAD_VALUE"), [])

    def test_negative_money_needs_allow_negative(self):
        # `balance` allows negatives; `plan_paid` does not
        fx = self.fixture("flat")
        self.assertIn(
            "plan_paid",
            [f.field for f in self.only(self.pre(fx, plan_paid="-1.00"), "E_BAD_VALUE")],
        )
        self.assertNotIn(
            "balance", [f.field for f in self.only(self.pre(fx, balance="-1.00"), "E_BAD_VALUE")]
        )

    def test_non_scalar_value(self):
        report = self.pre(self.fixture("flat"), member_name=["a", "b"])
        self.assertIn("member_name", [f.field for f in self.only(report, "E_BAD_VALUE")])

    def test_bad_table_cell_names_row_and_column(self):
        rows = [
            {"date": "2026-01-02", "amount": "400.25"},
            {"date": "not-a-date", "amount": "800.25"},
        ]
        report = self.pre(self.fixture("flat"), tables={"items": rows})
        self.assertIn("items[2].date", [f.field for f in self.only(report, "E_BAD_VALUE")])


class TestRows(PreCase):
    def test_more_rows_than_slots(self):
        rows = [{"date": f"2026-01-0{i + 1}", "amount": "1.00"} for i in range(7)]
        report = self.pre(
            self.fixture("flat"),
            tables={"items": rows},
            item_count="7",
            total="7.00",
            plan_paid="0.00",
            balance="7.00",
        )
        found = self.only(report, "E_TOO_MANY_ROWS")
        self.assertEqual([f.field for f in found], ["items"])
        values = [v for _, v in found[0].params]
        self.assertIn(3, values)
        self.assertNotIn(7, values)
        self.assertNotIn("7", found[0].message)

    def test_exactly_slots_rows_is_fine(self):
        rows = [{"date": f"2026-01-0{i + 1}", "amount": "1.00"} for i in range(3)]
        report = self.pre(
            self.fixture("flat"),
            tables={"items": rows},
            item_count="3",
            total="3.00",
            plan_paid="0.00",
            balance="3.00",
        )
        self.assertEqual(self.only(report, "E_TOO_MANY_ROWS"), [])


class TestUnknownKeys(PreCase):
    def test_unknown_value_key_warns_with_a_suggestion(self):
        report = self.pre(self.fixture("flat"), member_nam="x")
        found = self.only(report, "W_UNKNOWN_KEY")
        self.assertEqual([(f.field, f.level) for f in found], [("member_nam", "warn")])
        shown = found[0].message + " ".join(str(v) for _, v in found[0].params)
        self.assertIn("member_name", shown)

    def test_unknown_table_and_column_and_top_level_keys(self):
        fx = self.fixture("flat")
        data = fill_data("flat")
        data["tables"]["itemz"] = [{"date": "2026-01-02"}]
        data["tables"]["items"][0]["amunt"] = "1.00"
        data["bogus_section"] = "x"
        fx.fill.write_text(dump_fill(data), encoding="utf-8")
        report = validate_pre(load_spec(fx.spec), load_fill(fx.fill))
        fields = [f.field for f in self.only(report, "W_UNKNOWN_KEY")]
        self.assertEqual(len(fields), 3)
        self.assertEqual(len([f for f in fields if "itemz" in f]), 1, fields)
        self.assertEqual(len([f for f in fields if "amunt" in f]), 1, fields)
        self.assertIn("bogus_section", fields)

    def test_warning_exit_zero_and_strict_one(self):
        report = self.pre(self.fixture("flat"), member_nam="x")
        self.assertEqual((report.exit_code(), report.exit_code(strict=True)), (0, 1))


class TestRulesAtPre(PreCase):
    def test_broken_totals_report_e_rule_and_correct_ones_do_not(self):
        fx = self.fixture("flat")
        self.assertEqual(self.only(self.pre(fx), "E_RULE"), [])
        bad = self.pre(fx, total="4817263.59")
        self.assertTrue(self.only(bad, "E_RULE"))
        for f in self.only(bad, "E_RULE"):
            self.assertNotIn("4817263", f.message)

    def test_count_rule(self):
        report = self.pre(self.fixture("flat"), item_count="3")
        self.assertTrue(self.only(report, "E_RULE"))


class TestAttachments(PreCase):
    def test_missing_attachment_is_named_by_index_never_by_path(self):
        fx = self.fixture("flat")
        os.remove(fx.attachments[1])
        report = validate_pre(load_spec(fx.spec), load_fill(fx.fill))
        found = self.only(report, "E_ATTACHMENT_MISSING")
        self.assertEqual([f.field for f in found], ["attachments[2]"])
        self.assertNotIn("receipt", found[0].message)

    def test_non_pdf_and_corrupt_attachments(self):
        fx = self.fixture("flat")
        fx.attachments[0].write_bytes(b"\xff\xd8\xff\xe0 pretend jpeg")
        fx.attachments[1].write_bytes(b"%PDF-1.4 truncated nonsense")
        report = validate_pre(load_spec(fx.spec), load_fill(fx.fill))
        self.assertEqual(
            [f.field for f in self.only(report, "E_ATTACHMENT_MISSING")],
            ["attachments[1]", "attachments[2]"],
        )

    def test_valid_attachments_are_clean(self):
        fx = self.fixture("flat")
        extra = make_attachment(fx.root / "receipts" / "extra.pdf", pages=3, tag="z")
        fx.fill.write_text(
            dump_fill(
                fill_data("flat", attachments=["receipts/receipt-1.pdf", "receipts/extra.pdf"])
            ),
            encoding="utf-8",
        )
        self.assertTrue(extra.exists())
        report = validate_pre(load_spec(fx.spec), load_fill(fx.fill))
        self.assertEqual(self.only(report, "E_ATTACHMENT_MISSING"), [])

    def test_directory_as_attachment_is_missing(self):
        fx = self.fixture("flat")
        os.remove(fx.attachments[0])
        os.mkdir(fx.attachments[0])
        report = validate_pre(load_spec(fx.spec), load_fill(fx.fill))
        self.assertEqual(
            [f.field for f in self.only(report, "E_ATTACHMENT_MISSING")], ["attachments[1]"]
        )


class TestFormMismatch(PreCase):
    def test_fill_for_another_form(self):
        fx = self.fixture("flat")
        fx.fill.write_text(dump_fill(fill_data("flat", form="other-form")), encoding="utf-8")
        report = validate_pre(load_spec(fx.spec), load_fill(fx.fill))
        self.assertEqual(
            [f.code for f in report.findings if f.level == "error"], ["E_FORM_MISMATCH"]
        )


class TestCliDiscoveryAndLoadErrors(PreCase):
    def run_discovery(self, fx: Fixture, *extra: str, env: dict[str, str] | None = None):
        patch = {"HOME": os.path.join(self.tmpdir, "home"), "DANCING_BEAR_FORMS_DIR": ""}
        patch.update(env or {})
        with mock.patch.dict(os.environ, patch):
            return run_forms("validate", str(fx.fill), "--format", "json", *extra)

    def test_spec_next_to_the_fill_is_found(self):
        fx = self.fixture("flat")
        result = self.run_discovery(fx)
        self.assertEqual(result.rc, 0, result.out)

    def test_no_spec_anywhere_is_spec_not_found(self):
        fx = self.fixture("flat")
        fx.spec.unlink()
        result = self.run_discovery(fx)
        self.assertEqual(result.rc, 1)
        self.assertEqual(result.codes(), ["E_SPEC_NOT_FOUND"])

    def test_discovery_never_selects_the_fill_itself(self):
        fx = self.fixture("flat")
        fx.spec.unlink()
        clash = fx.root / f"{fx.form}.yaml"
        shutil.copyfile(fx.fill, clash)  # fill content saved under the spec's discovery name
        result = run_forms("validate", str(clash), "--format", "json")
        self.assertEqual(result.codes(), ["E_SPEC_NOT_FOUND"])

    def test_env_dir_beats_the_fill_dir(self):
        fx = self.fixture("flat")
        good = Path(self.tmpdir) / "forms-dir"
        good.mkdir()
        shutil.copyfile(fx.spec, good / f"{fx.form}.yaml")
        shutil.copyfile(fx.pdf, good / fx.pdf.name)
        fx.spec.write_text("not: [valid", encoding="utf-8")
        result = self.run_discovery(fx, env={"DANCING_BEAR_FORMS_DIR": str(good)})
        self.assertEqual(result.rc, 0, result.out)

    def test_explicit_spec_beats_env(self):
        fx = self.fixture("flat")
        garbage = Path(self.tmpdir) / "forms-dir"
        garbage.mkdir()
        (garbage / f"{fx.form}.yaml").write_text("not: [valid", encoding="utf-8")
        result = self.run_discovery(
            fx, "--spec", str(fx.spec), env={"DANCING_BEAR_FORMS_DIR": str(garbage)}
        )
        self.assertEqual(result.rc, 0, result.out)

    def test_spec_for_another_form_is_a_form_mismatch(self):
        fx = self.fixture("flat")
        text = fx.spec.read_text(encoding="utf-8").replace(
            "form: sample-claim", "form: another-form", 1
        )
        fx.spec.write_text(text, encoding="utf-8")
        result = self.run_discovery(fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_FORM_MISMATCH", result.codes())

    def test_bad_form_id_is_a_fill_error(self):
        fx = self.fixture("flat")
        fx.fill.write_text(dump_fill(fill_data("flat", form="../../x")), encoding="utf-8")
        result = self.run_discovery(fx)
        self.assertEqual((result.rc, result.codes()), (1, ["E_FILL"]))

    def test_broken_spec_is_e_spec_in_the_requested_format(self):
        fx = self.fixture("flat")
        fx.spec.write_text("form: [unclosed", encoding="utf-8")
        result = self.run_discovery(fx, "--spec", str(fx.spec))
        self.assertEqual((result.rc, result.codes()), (1, ["E_SPEC"]))
        self.assertIs(result.json()["ok"], False)

    def test_broken_fill_is_e_fill(self):
        fx = self.fixture("flat")
        fx.fill.write_text(f"form: sample-claim\nvalues: [{sentinel(1)}\n", encoding="utf-8")
        result = self.run_discovery(fx)
        self.assertEqual((result.rc, result.codes()), (1, ["E_FILL"]))

    def test_unquoted_value_warns_and_strict_fails(self):
        fx = self.fixture("flat")
        text = fx.fill.read_text(encoding="utf-8").replace("'1200.50'", "1200.50", 1)
        fx.fill.write_text(text, encoding="utf-8")
        loose = self.run_discovery(fx)
        self.assertEqual(loose.rc, 0)
        self.assertIn("W_UNQUOTED_VALUE", loose.codes())
        self.assertEqual(self.run_discovery(fx, "--strict").rc, 1)

    def test_pre_alone_needs_no_pdf(self):
        fx = self.fixture("flat")
        fx.pdf.unlink()
        result = self.run_discovery(fx, "--spec", str(fx.spec))
        self.assertEqual(result.rc, 0, result.out)


if __name__ == "__main__":
    unittest.main()
