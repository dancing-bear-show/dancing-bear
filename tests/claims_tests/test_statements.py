"""claims.statements: parsing, skips, identity dedupe and the integrity gate."""

from __future__ import annotations

import subprocess
import unittest
import unittest.mock as mock
from pathlib import Path

from claims.report import ACTION_CHECK, FollowUp, build_reconciliation
from claims.statements import (
    StatementIntegrityError,
    StatementReadError,
    load_statements,
    parse_statement,
    pdf_to_text,
    read_statement_text,
)
from core.cli_errors import ConfigError
from tests.claims_tests.fixtures import (
    TODAY,
    Claim,
    ClaimsEnv,
    Item,
    Service,
    Statement,
    simple_statement,
)

OCT3 = "October 3, 2026"
_HEAD = """
                                                     November 20, 2026
  Contract number
  Example Employer Plan 999999
  Details of your claims
  Claim for PAT EXAMPLE
   Claim Number C-1
   October 3, 2026
    Chiropractor                            80.00      80.00    0.00  90%      72.00
"""
DATE_RESET_CLAIM_NUMBER = (
    _HEAD
    + """   Claim Number C-2
    Chiropractor                            50.00      50.00    0.00  90%      45.00
  Total for PAT EXAMPLE     $80.00    $72.00
"""
)
DATE_RESET_CLAIM_FOR = (
    _HEAD
    + """  Claim for SAM
    Chiropractor                            60.00      60.00    0.00  90%      54.00
  Total for PAT EXAMPLE     $80.00    $72.00
  Total for SAM     $0.00    $0.00
"""
)


class EnvCase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = ClaimsEnv()
        self.addCleanup(self.env.cleanup)
        self.cfg = self.env.config()

    def parse(self, stmt: Statement, fname: str = "s.txt"):
        return parse_statement(stmt.text(), fname, self.cfg)


class TestParseLines(EnvCase):
    def test_plain_statement(self) -> None:
        rows = self.parse(simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0)))
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(
            (r.person, r.date, r.claimed, r.eligible, r.pct, r.paid, r.group, r.stmt_date),
            ("Pat", "2026-10-03", 80.0, 80.0, 90, 72.0, "Chiro", "2026-11-20"),
        )
        self.assertEqual(r.claim, "261120-AAA00-01")
        self.assertEqual(r.direct, "")

    def test_cob_column_takes_last_amount_as_paid(self) -> None:
        stmt = Statement(
            [Claim("PAT EXAMPLE", "C-1", [Service(OCT3, [Item("Drug", 40.0, 18.0, cob=20.0)])])]
        )
        r = self.parse(stmt)[0]
        self.assertEqual((r.claimed, r.paid), (40.0, 18.0))

    def test_without_cob_column_paid_is_not_the_cob_value(self) -> None:
        stmt = Statement([Claim("PAT EXAMPLE", "C-1", [Service(OCT3, [Item("Drug", 40.0, 36.0)])])])
        self.assertEqual(self.parse(stmt)[0].paid, 36.0)

    def test_continuation_description_joins_previous_row(self) -> None:
        item = Item("1. (DIN 00000001)", 30.0, 27.0, above="EXAMPLEMYCIN 5MG")
        stmt = Statement([Claim("PAT EXAMPLE", "C-1", [Service(OCT3, [item])])])
        r = self.parse(stmt)[0]
        self.assertEqual(r.desc, "EXAMPLEMYCIN 5MG 1. (DIN 00000001)")
        self.assertEqual(r.group, "Drugs")

    def test_plain_description_is_not_joined(self) -> None:
        item = Item("Chiropractor", 80.0, 72.0, above="SOME HEADER")
        stmt = Statement([Claim("PAT EXAMPLE", "C-1", [Service(OCT3, [item])])])
        self.assertEqual(self.parse(stmt)[0].desc, "Chiropractor")

    def test_note_codes_from_claim_and_line_minus_ignored(self) -> None:
        item = Item("Chiropractor", 80.0, 60.0, notes="X02, X90")
        stmt = Statement([Claim("PAT EXAMPLE", "C-1", [Service(OCT3, [item])], notes="X01")])
        self.assertEqual(self.parse(stmt)[0].notes, ("X01", "X02"))

    def test_unmatched_line_format_is_ignored_and_fails_total(self) -> None:
        stmt = simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        broken = stmt.text().replace("90%", "90 pct")
        with self.assertRaises(StatementIntegrityError):
            parse_statement(broken, "s.txt", self.cfg)

    def test_unknown_statement_name_aborts(self) -> None:
        with self.assertRaises(StatementIntegrityError) as ctx:
            self.parse(simple_statement(("NEW PERSON", OCT3, "Chiropractor", 80.0, 72.0)), "x.txt")
        self.assertIn("x.txt", str(ctx.exception))
        self.assertIn("NEW PERSON", str(ctx.exception))
        self.assertIn("people.<key>.statement_name", ctx.exception.hint or "")

    def test_date_does_not_carry_into_the_next_claim_number(self) -> None:
        # C-2 prints no service date. With the reset its line is not parsed and
        # Pat's total (80) ties; without it the line inherits October 3 and the
        # total check fails.
        rows = parse_statement(DATE_RESET_CLAIM_NUMBER, "s.txt", self.cfg)
        self.assertEqual(
            [(r.claim, r.date, r.claimed) for r in rows], [("C-1", "2026-10-03", 80.0)]
        )

    def test_date_does_not_carry_into_the_next_claim_for(self) -> None:
        rows = parse_statement(DATE_RESET_CLAIM_FOR, "s.txt", self.cfg)
        self.assertEqual([(r.person, r.claimed) for r in rows], [("Pat", 80.0)])

    def test_lines_before_details_are_ignored(self) -> None:
        text = "  Summary\n    Chiropractor   80.00  80.00  0.00  90%  72.00\n"
        self.assertEqual(parse_statement(text, "s.txt", self.cfg), [])


class TestDirectBilled(EnvCase):
    def test_paid_to_provider_marks_direct(self) -> None:
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), payee="EXAMPLE CLINIC"
        )
        self.assertEqual(self.parse(stmt)[0].direct, "EXAMPLE CLINIC")

    def test_paid_to_account_is_not_direct(self) -> None:
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), payee="your Account"
        )
        self.assertEqual(self.parse(stmt)[0].direct, "")


class TestIntegrityGate(EnvCase):
    def test_total_mismatch_raises_naming_file(self) -> None:
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), total_override={"PAT EXAMPLE": 95.0}
        )
        with self.assertRaises(StatementIntegrityError) as ctx:
            self.parse(stmt, "Claim Statement 7.txt")
        self.assertIn("Claim Statement 7.txt", str(ctx.exception))
        self.assertIn("95.00", str(ctx.exception))

    def test_paid_total_mismatch_raises(self) -> None:
        # Claimed ties; the paid column was misread (e.g. a COB amount taken as paid).
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0),
            paid_total_override={"PAT EXAMPLE": 60.0},
        )
        with self.assertRaises(StatementIntegrityError) as ctx:
            self.parse(stmt, "Claim Statement 8.txt")
        self.assertIn("Claim Statement 8.txt", str(ctx.exception))
        self.assertIn(
            "paid total for Pat is 60.00 but parsed lines sum to 72.00", str(ctx.exception)
        )

    def test_paid_total_ties_with_cob_column(self) -> None:
        stmt = Statement(
            [
                Claim(
                    "PAT EXAMPLE",
                    "261120-AAA00-01",
                    [Service(OCT3, [Item("Chiropractor", 80.0, 30.0, cob=40.0)])],
                )
            ]
        )
        self.assertEqual([ln.paid for ln in self.parse(stmt)], [30.0])

    def test_lines_without_any_total_row_raise(self) -> None:
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), omit_totals={"PAT EXAMPLE"}
        )
        with self.assertRaises(StatementIntegrityError) as ctx:
            self.parse(stmt, "nototal.txt")
        self.assertIn("nototal.txt", str(ctx.exception))
        self.assertIn("no 'Total for' rows", str(ctx.exception))

    def test_person_without_a_total_row_raises(self) -> None:
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0),
            ("SAM", OCT3, "Chiropractor", 60.0, 54.0),
            omit_totals={"SAM"},
        )
        with self.assertRaises(StatementIntegrityError) as ctx:
            self.parse(stmt)
        self.assertIn("no total row for Sam", str(ctx.exception))

    def test_matching_totals_for_two_people_pass(self) -> None:
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0),
            ("SAM", OCT3, "Speech therapy", 1200.5, 1080.45),
        )
        self.assertEqual(len(self.parse(stmt)), 2)

    def test_load_statements_propagates(self) -> None:
        self.env.add_statement(
            "ok.txt", simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        )
        bad = simple_statement(
            ("SAM", OCT3, "Chiropractor", 50.0, 45.0), total_override={"SAM": 1.0}
        )
        self.env.add_statement("zz-bad.txt", bad)
        with self.assertRaises(StatementIntegrityError):
            load_statements(self.cfg)


class TestLoadAndSkip(EnvCase):
    def test_skips_other_contract_and_estimate(self) -> None:
        self.env.add_statement(
            "a.txt",
            simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), contract="111111"),
        )
        self.env.add_statement(
            "b.txt",
            simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), estimate=True),
        )
        self.env.add_statement(
            "c.txt", simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 81.0, 72.0))
        )
        result = load_statements(self.cfg)
        reasons = {s.file: s.reason for s in result.skipped}
        self.assertEqual(reasons["a.txt"], "different contract")
        self.assertIn("expense estimate", reasons["b.txt"])
        self.assertEqual(result.files, ["c.txt"])
        self.assertEqual([ln.id for ln in result.lines], [0])

    def test_contract_must_match_whole_digits(self) -> None:
        for contract in ("1999999", "9999990"):
            with self.subTest(contract=contract):
                stmt = simple_statement(
                    ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), contract=contract
                )
                self.env.add_statement("a.txt", stmt)
                result = load_statements(self.cfg)
                self.assertEqual([s.reason for s in result.skipped], ["different contract"])
                self.assertEqual(result.lines, [])

    def test_estimate_marker_only_counts_near_the_top(self) -> None:
        stmt = simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        text = stmt.text() + "\n" * 10 + " " * 4000 + "expense estimate\n"
        self.env.add_statement("late.txt", text)
        self.assertEqual(load_statements(self.cfg).files, ["late.txt"])

    def test_same_statement_twice_is_deduped(self) -> None:
        stmt = simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        self.env.add_statement("one.txt", stmt)
        # Different bytes (a re-render), same identity.
        self.env.add_statement("two.txt", stmt.text() + "\n\nPage 2 of 2\n")
        result = load_statements(self.cfg)
        self.assertEqual(result.files, ["one.txt"])
        self.assertEqual(len(result.lines), 1)
        self.assertEqual(result.skipped[0].reason, "duplicate of an earlier statement")

    def test_same_identity_with_different_paid_is_flagged(self) -> None:
        self.env.add_statement(
            "one.txt", simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        )
        self.env.add_statement(
            "two.txt", simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 60.0))
        )
        result = load_statements(self.cfg)
        self.assertEqual(result.files, ["one.txt"])
        self.assertIn("PAID AMOUNTS DIFFER", result.skipped[0].reason)
        self.assertIn("one.txt", result.skipped[0].reason)

    def test_different_paid_duplicate_becomes_a_check_followup(self) -> None:
        self.env.add_statement(
            "one.txt", simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        )
        self.env.add_statement(
            "two.txt", simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 60.0))
        )
        rec = build_reconciliation(self.cfg, load_statements(self.cfg), [], [], TODAY)
        self.assertEqual(
            rec.followups,
            [
                FollowUp(
                    ACTION_CHECK,
                    "2026-11-20",
                    "Pat",
                    "two.txt",
                    "duplicate of one.txt",
                    -12.0,
                    "same statement, paid amounts differ: check for an adjustment",
                )
            ],
        )

    def test_identical_duplicate_adds_no_followup(self) -> None:
        stmt = simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        self.env.add_statement("one.txt", stmt)
        self.env.add_statement("two.txt", stmt)
        rec = build_reconciliation(self.cfg, load_statements(self.cfg), [], [], TODAY)
        self.assertEqual(rec.followups, [])

    def test_same_date_different_claims_are_not_deduped(self) -> None:
        self.env.add_statement(
            "one.txt", simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        )
        self.env.add_statement(
            "two.txt",
            simple_statement(
                ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0), number="261120-AAA00-02"
            ),
        )
        self.assertEqual(len(load_statements(self.cfg).lines), 2)

    def test_two_identical_lines_on_one_statement_are_kept(self) -> None:
        stmt = simple_statement(
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0),
            ("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0),
        )
        self.env.add_statement("one.txt", stmt)
        self.assertEqual(len(load_statements(self.cfg).lines), 2)

    def test_notes_harvested_and_empty_statement_skipped(self) -> None:
        stmt = simple_statement(("PAT EXAMPLE", OCT3, "Chiropractor", 80.0, 72.0))
        stmt.note_defs = {"X01": "Reasonable limit applied."}
        self.env.add_statement("a.txt", stmt)
        empty = Statement([], note_defs={"X05": "Something else."})
        self.env.add_statement("b.txt", empty)
        result = load_statements(self.cfg)
        self.assertEqual(
            result.notes, {"X01": "Reasonable limit applied.", "X05": "Something else."}
        )
        self.assertIn("no claim lines", {s.reason for s in result.skipped})

    def test_missing_dir_and_other_files(self) -> None:
        self.assertEqual(load_statements(self.cfg).lines, [])
        self.env.statements.mkdir()
        (self.env.statements / "notes.md").write_text("x")
        self.assertEqual(load_statements(self.cfg).files, [])


class TestPdfToText(unittest.TestCase):
    def test_missing_binary_is_a_clear_config_error(self) -> None:
        with mock.patch("claims.statements.shutil.which", return_value=None):
            with self.assertRaises(ConfigError) as ctx:
                pdf_to_text(Path("x.pdf"))
        self.assertIn("pdftotext", str(ctx.exception))
        self.assertIn("poppler", ctx.exception.hint or "")

    def test_runs_layout_mode(self) -> None:
        done = subprocess.CompletedProcess([], 0, stdout="TEXT", stderr="")
        with (
            mock.patch("claims.statements.shutil.which", return_value="/bin/pdftotext"),
            mock.patch("claims.statements.subprocess.run", return_value=done) as run,
        ):
            self.assertEqual(read_statement_text(Path("a.pdf")), "TEXT")
        self.assertEqual(run.call_args.args[0], ["/bin/pdftotext", "-layout", "a.pdf", "-"])

    def test_failure_names_file(self) -> None:
        err = subprocess.CalledProcessError(1, "pdftotext", stderr="Syntax Error\n")
        with (
            mock.patch("claims.statements.shutil.which", return_value="/bin/pdftotext"),
            mock.patch("claims.statements.subprocess.run", side_effect=err),
        ):
            with self.assertRaises(StatementReadError) as ctx:
                pdf_to_text(Path("/x/bad.pdf"))
        self.assertIn("bad.pdf", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
