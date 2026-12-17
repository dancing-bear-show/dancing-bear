"""claims CLI end to end on synthetic statements (.txt) and rows.csv."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
import unittest.mock as mock

import openpyxl

from claims.cli import main
from tests.agentic_builder_contract import AgenticBuilderContractMixin
from tests.agentic_cli_contract import AgenticCLIContractMixin
from tests.claims_tests.fixtures import Claim, ClaimsEnv, Item, Service, Statement, simple_statement
from tests.cli_no_subcommand_contract import NoSubcommandContractMixin
from tests.cli_separator_contract import SeparatorContractMixin

AS_OF = "2026-12-16"
SHEETS = ["Summary", "Follow-ups", "Receipts", "Caps 2026", "Direct-billed & other", "Note codes"]


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Scenario(unittest.TestCase):
    def setUp(self) -> None:
        self.env = ClaimsEnv()
        self.addCleanup(self.env.cleanup)
        self.cfg_arg = ("--config", str(self.env.config_path))
        main_stmt = simple_statement(
            ("PAT EXAMPLE", "October 3, 2026", "Chiropractor", 80.0, 72.0),
            ("PAT EXAMPLE", "October 4, 2026", "Chiropractor", 80.0, 50.0),
            ("PAT EXAMPLE", "October 5, 2026", "Chiropractor", 60.0, 54.0),
            ("PAT EXAMPLE", "October 6, 2026", "Speech therapy", 100.0, 0.0),
        )
        main_stmt.claims[0].notes = "X01"
        main_stmt.note_defs = {
            "X01": "Reasonable and customary limit.",
            "X03": "Form total differs.",
        }
        self.env.add_statement("Claim Statement.txt", main_stmt)
        direct = Statement(
            [
                Claim(
                    "SAM",
                    "261120-AAA00-09",
                    [Service("October 9, 2026", [Item("Acupuncture", 90.0, 81.0, notes="X03")])],
                )
            ],
            payee="EXAMPLE CLINIC",
        )
        self.env.add_statement("Claim Statement (2).txt", direct)
        self.env.add_rows(
            1,
            [
                ["2026-10-03", "Pat", "Chiro", "Clinic A", "INV-1", "80"],
                ["2026-10-04", "Pat", "Chiro", "Clinic A", "INV-2", "80"],
                ["2026-10-05", "Sam", "Chiro", "Clinic A", "INV-3", "60"],
                ["2026-10-06", "Pat", "Speech", "Clinic B", "INV-4", "100"],
                ["2026-10-07", "Pat", "Chiro", "Clinic A", "INV-5", "70"],
                ["2026-10-08", "Pat", "Chiro", "Clinic A", "INV-6", "75"],
            ],
        )
        self.env.add_rows(2, [["2026-10-08", "Pat", "Chiro", "Clinic A", "INV-6", "75"]])
        self.env.add_rows(3, [["2026-12-01", "Pat", "Chiro", "Clinic A", "INV-7", "80"]])


class TestReconcile(Scenario):
    def reconcile_json(self) -> dict:
        rc, out, err = run("reconcile", *self.cfg_arg, "--as-of", AS_OF, "--format", "json")
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_statuses(self) -> None:
        data = self.reconcile_json()
        got = {(r["round"], r["invoice"]): r["status"] for r in data["receipts"]}
        self.assertEqual(
            got,
            {
                ("s1", "INV-1"): "Paid",
                ("s1", "INV-2"): "Paid (reduced)",
                ("s1", "INV-3"): "Paid - wrong person",
                ("s1", "INV-4"): "NOT PAID",
                ("s1", "INV-5"): "MISSING - resubmit",
                ("s1", "INV-6"): "Resubmitted in s2",
                ("s2", "INV-6"): "Awaiting statement",
                ("s3", "INV-7"): "Not mailed yet",
            },
        )
        reduced = next(r for r in data["receipts"] if r["invoice"] == "INV-2")
        self.assertIn("reasonable limit", reduced["why"])
        self.assertEqual(reduced["short"], 22.0)

    def test_summary_followups_and_unmatched(self) -> None:
        data = self.reconcile_json()
        s1 = data["summary"][0]
        self.assertEqual(
            (s1["round"], s1["receipts"], s1["not_on_statement"], s1["wrong_person"]),
            ("s1", 6, 2, 1),
        )
        self.assertEqual(s1["status_counts"]["Paid"], 2)  # wrong-person counted under Paid
        actions = {(f["action"], f["ref"]) for f in data["followups"]}
        self.assertEqual(
            actions,
            {
                ("Resubmit", "INV-5"),
                ("Call insurer: re-attribute", "INV-3"),
                ("Check", "INV-4"),
                ("FYI", "261120-AAA00-09"),
            },
        )
        self.assertEqual([u["paid_to"] for u in data["unmatched"]], ["EXAMPLE CLINIC"])
        self.assertEqual(data["statement_files"], 2)
        self.assertEqual(data["notes"]["X03"], "Form total differs.")

    def test_workbook_written_with_reference_sheets(self) -> None:
        data = self.reconcile_json()
        wb = openpyxl.load_workbook(data["workbook"])
        self.assertEqual(wb.sheetnames, SHEETS)
        hdr = [c.value for c in wb["Receipts"][1]]
        self.assertEqual(
            hdr[:8],
            ["Date", "Person", "Category", "Provider", "Invoice", "Claimed", "Round", "Status"],
        )
        self.assertEqual(wb["Receipts"].max_row, 9)
        caps_note = wb["Caps 2026"].cell(wb["Caps 2026"].max_row, 1).value
        self.assertIn("90%", caps_note)

    def test_text_output_and_out_path(self) -> None:
        target = self.env.root / "custom" / "t.xlsx"
        rc, out, _ = run("reconcile", *self.cfg_arg, "--as-of", AS_OF, "--out", str(target))
        self.assertEqual(rc, 0)
        self.assertTrue(target.is_file())
        self.assertIn("2 statements", out)
        self.assertIn("follow-ups:", out)
        self.assertIn("Resubmit 2026-10-07 Pat INV-5", out)

    def test_integrity_failure_aborts_and_writes_nothing(self) -> None:
        bad = simple_statement(
            ("PAT EXAMPLE", "October 7, 2026", "Chiropractor", 70.0, 63.0),
            total_override={"PAT EXAMPLE": 140.0},
        )
        self.env.add_statement("Claim Statement (3).txt", bad)
        rc, out, err = run("reconcile", *self.cfg_arg, "--as-of", AS_OF, "--format", "json")
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("Claim Statement (3).txt", err)
        self.assertFalse((self.env.out / "claims-tracker.xlsx").exists())

    def test_text_lists_each_skipped_file_with_reason(self) -> None:
        other = simple_statement(
            ("PAT EXAMPLE", "October 3, 2026", "Chiropractor", 80.0, 72.0), contract="111111"
        )
        self.env.add_statement("Claim Statement (old plan).txt", other)
        rc, out, _ = run("reconcile", *self.cfg_arg, "--as-of", AS_OF)
        self.assertEqual(rc, 0)
        self.assertIn("(1 skipped)", out)
        self.assertIn("  skipped Claim Statement (old plan).txt: different contract", out)

    def test_no_statements_with_mailed_rounds_aborts(self) -> None:
        for p in self.env.statements.iterdir():
            p.unlink()
        rc, out, err = run("reconcile", *self.cfg_arg, "--as-of", AS_OF)
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("no statements loaded", err)
        self.assertIn("s1, s2", err)
        self.assertFalse((self.env.out / "claims-tracker.xlsx").exists())

    def test_no_statements_and_nothing_mailed_is_fine(self) -> None:
        env = ClaimsEnv(rounds={3: {"dir": "round-3"}})
        self.addCleanup(env.cleanup)
        rc, _, err = run("reconcile", "--config", str(env.config_path), "--as-of", AS_OF)
        self.assertEqual(rc, 0, err)

    def test_xlsx_warnings_go_to_stderr(self) -> None:
        d = self.env.root / "data" / "round-3"
        (d / "rows.csv").unlink()
        wb = openpyxl.Workbook()
        wb.active.append(["Date", "Person", "Category", "Provider", "Amount"])
        wb.active.append(["2026-12-01", "Pat", "Chiro", "X", 80])
        wb.active.append([None, None, None, "see attached", 80])
        wb.save(d / "legacy.xlsx")
        rc, out, err = run("reconcile", *self.cfg_arg, "--as-of", AS_OF)
        self.assertEqual(rc, 0)
        self.assertIn("warning:", err)
        self.assertIn("skipped 1 non-empty row(s) with no date", err)
        self.assertNotIn("warning:", out)

    def test_workbook_replaced_atomically(self) -> None:
        target = self.env.out / "claims-tracker.xlsx"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old")
        rc, _, _ = run("reconcile", *self.cfg_arg, "--as-of", AS_OF)
        self.assertEqual(rc, 0)
        self.assertEqual(openpyxl.load_workbook(target).sheetnames, SHEETS)
        self.assertEqual([p.name for p in target.parent.iterdir()], ["claims-tracker.xlsx"])

    def test_failed_save_keeps_the_old_workbook_and_no_temp(self) -> None:
        target = self.env.out / "claims-tracker.xlsx"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old")
        with mock.patch("openpyxl.Workbook.save", side_effect=OSError("disk full")):
            rc, _, err = run("reconcile", *self.cfg_arg, "--as-of", AS_OF)
        self.assertEqual(rc, 1)
        self.assertIn("disk full", err)
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual([p.name for p in target.parent.iterdir()], ["claims-tracker.xlsx"])

    def test_bad_as_of(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            main(["reconcile", *self.cfg_arg, "--as-of", "12/16/2026"])
        self.assertEqual(ctx.exception.code, 2)

    def test_missing_config_exit_code(self) -> None:
        rc, _, err = run("reconcile", "--config", str(self.env.root / "nope.yaml"))
        self.assertEqual(rc, 3)
        self.assertIn("not found", err)


class TestCaps(Scenario):
    def test_json(self) -> None:
        rc, out, _ = run("caps", *self.cfg_arg, "--as-of", AS_OF, "--format", "json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        pat_chiro = next(c for c in data["caps"] if c["person"] == "Pat" and c["group"] == "Chiro")
        # Pat's statement lines: 72 + 50 + 54 (the line filed under Pat) = 176.
        self.assertEqual(pat_chiro["paid"], 176.0)
        self.assertEqual(pat_chiro["expected"], 67.5)  # s2 INV-6 awaiting; MISSING excluded
        sam_acu = next(
            c for c in data["caps"] if c["person"] == "Sam" and c["group"] == "Acupuncture"
        )
        self.assertEqual(sam_acu["paid"], 81.0)  # direct-billed counted

    def test_text(self) -> None:
        rc, out, _ = run("caps", *self.cfg_arg, "--as-of", AS_OF)
        self.assertEqual(rc, 0)
        self.assertIn("caps 2026", out)
        self.assertIn("Pat Chiro: cap 1000.00 paid 176.00", out)


class TestStatementsImport(Scenario):
    def test_import_text_and_json(self) -> None:
        dl = self.env.root / "dl"
        dl.mkdir()
        (dl / "Claim Statement 9.pdf").write_bytes(b"%PDF-1.4 x")
        (dl / "Claim Statement 10.pdf").write_text("not a pdf")
        rc, out, _ = run("statements", "import", *self.cfg_arg, "--from", str(dl), "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("would import 1, duplicate 0, skipped 1", out)
        self.assertIn("  ! Claim Statement 10.pdf (not a PDF)", out)
        self.assertFalse((self.env.statements / "Claim Statement 9.pdf").exists())
        rc, out, _ = run(
            "statements", "import", *self.cfg_arg, "--from", str(dl), "--format", "json"
        )
        self.assertEqual(json.loads(out)["imported"], ["Claim Statement 9.pdf"])
        self.assertTrue((self.env.statements / "Claim Statement 9.pdf").exists())

    def test_symlink_is_reported_as_skipped_symlink(self) -> None:
        dl = self.env.root / "dl"
        dl.mkdir()
        real = self.env.root / "elsewhere.pdf"
        real.write_bytes(b"%PDF-1.4 x")
        (dl / "Claim Statement 11.pdf").symlink_to(real)
        rc, out, _ = run("statements", "import", *self.cfg_arg, "--from", str(dl))
        self.assertEqual(rc, 0)
        self.assertIn("  ! Claim Statement 11.pdf (symlink skipped)", out)
        self.assertNotIn("not a PDF", out)
        rc, out, _ = run(
            "statements", "import", *self.cfg_arg, "--from", str(dl), "--format", "json"
        )
        skipped = json.loads(out)["skipped"]
        self.assertEqual(skipped, [{"name": "Claim Statement 11.pdf", "reason": "symlink skipped"}])

    def test_from_must_be_a_directory(self) -> None:
        rc, _, err = run(
            "statements", "import", *self.cfg_arg, "--from", str(self.env.root / "nope")
        )
        self.assertEqual(rc, 2)
        self.assertIn("not a directory", err)


class TestClaimsSeparator(SeparatorContractMixin, unittest.TestCase):
    MODULE_PATH = "claims.cli"
    APP_ID = "claims"


class TestClaimsNoSubcommand(NoSubcommandContractMixin, unittest.TestCase):
    MODULE_PATH = "claims.cli"
    EXPECTED_RC = 0
    EXPECTED_STREAM = "stdout"


class TestClaimsAgenticBuilder(AgenticBuilderContractMixin, unittest.TestCase):
    MODULE_PATH = "claims.agentic"
    APP_ID = "claims"


class TestClaimsAgenticCLI(AgenticCLIContractMixin, unittest.TestCase):
    MODULE_PATH = "claims.cli"
    APP_ID = "claims"


if __name__ == "__main__":
    unittest.main()
