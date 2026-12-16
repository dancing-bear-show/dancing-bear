"""claims.receipts: rows.csv, legacy xlsx, person mapping, grouping, resubmits."""

from __future__ import annotations

import unittest
from datetime import datetime

import openpyxl

from claims.receipts import load_receipts, person_key, receipt_group
from core.cli_errors import ConfigError
from tests.claims_tests.fixtures import ClaimsEnv


class ReceiptCase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = ClaimsEnv()
        self.addCleanup(self.env.cleanup)
        self.cfg = self.env.config()

    def xlsx(self, rnd: int, header: list[str], rows: list[list], name: str = "round.xlsx") -> None:
        d = self.env.root / "data" / f"round-{rnd}"
        d.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(header)
        for r in rows:
            ws.append(r)
        wb.save(d / name)


class TestCsv(ReceiptCase):
    def test_loads_rows(self) -> None:
        self.env.add_rows(
            1, [["2026-10-03", "Pat", "Chiropractic", "Example Clinic", "INV-1", "80.00"]]
        )
        rs = load_receipts(self.cfg)
        r = rs.receipts[0]
        self.assertEqual(
            (r.round, r.date, r.person, r.group, r.amount, r.invoice),
            (1, "2026-10-03", "Pat", "Chiro", 80.0, "INV-1"),
        )
        self.assertEqual(rs.empty_rounds, [2, 3])

    def test_missing_column_and_bad_amount(self) -> None:
        path = self.env.add_rows(1, [])
        path.write_text("date,person\n2026-10-03,Pat\n")
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("missing column", str(ctx.exception))
        self.env.add_rows(1, [["2026-10-03", "Pat", "Chiro", "X", "", "eighty"]])
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("not a number", str(ctx.exception))

    def test_csv_wins_over_xlsx(self) -> None:
        self.xlsx(
            1,
            ["Date", "Person", "Category", "Provider", "Amount"],
            [["2026-01-01", "Pat", "Chiro", "X", 1]],
        )
        self.env.add_rows(1, [["2026-10-03", "Pat", "Chiro", "X", "", "80"]])
        self.assertEqual([r.amount for r in load_receipts(self.cfg).receipts], [80.0])


class TestXlsx(ReceiptCase):
    def test_header_variants_and_notes_invoice(self) -> None:
        self.xlsx(
            1,
            ["Date", "Person", "Category", "Provider", "Amount ($)", "Notes"],
            [
                [
                    datetime(2026, 10, 3, 9, 30),
                    "Pat Example",
                    "Speech therapy",
                    "Clinic A",
                    120,
                    "Invoice #4471 paid",
                ],
                ["2026-10-04", "Sam", "Vision", "Optical B", 300.5, "reinvoice 99 later"],
                [
                    "2026-10-05",
                    "Sam",
                    "Vision",
                    "Optical B",
                    "n/a",
                    "",
                ],  # no numeric amount: skipped
                [None, None, None, None, None, None],
            ],
        )
        rs = load_receipts(self.cfg).receipts
        self.assertEqual(len(rs), 2)
        self.assertEqual(
            (rs[0].date, rs[0].person, rs[0].invoice, rs[0].group),
            ("2026-10-03", "Pat", "4471", "Speech"),
        )
        # Word boundary: "reinvoice 99" is not an invoice reference.
        self.assertEqual(rs[1].invoice, "")

    def test_invoice_column_preferred(self) -> None:
        self.xlsx(
            1,
            ["Date", "Person", "Category", "Provider", "Amount", "Invoice", "Notes"],
            [["2026-10-03", "Pat", "Chiro", "X", 80, "A-1", "inv 22"]],
        )
        self.assertEqual(load_receipts(self.cfg).receipts[0].invoice, "A-1")

    def test_missing_column(self) -> None:
        self.xlsx(1, ["Date", "Person", "Category", "Provider"], [])
        with self.assertRaises(ConfigError):
            load_receipts(self.cfg)

    def test_several_xlsx_is_ambiguous_unless_named(self) -> None:
        hdr = ["Date", "Person", "Category", "Provider", "Amount"]
        self.xlsx(1, hdr, [["2026-10-03", "Pat", "Chiro", "X", 80]], name="a.xlsx")
        self.xlsx(1, hdr, [["2026-10-03", "Pat", "Chiro", "X", 90]], name="b.xlsx")
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("several xlsx", str(ctx.exception))
        env = ClaimsEnv(
            rounds={1: {"dir": str(self.env.root / "data" / "round-1"), "xlsx": "b.xlsx"}}
        )
        self.addCleanup(env.cleanup)
        self.assertEqual([r.amount for r in load_receipts(env.config()).receipts], [90.0])

    def test_named_xlsx_missing(self) -> None:
        (self.env.root / "data" / "round-1").mkdir(parents=True)
        env = ClaimsEnv(
            rounds={1: {"dir": str(self.env.root / "data" / "round-1"), "xlsx": "nope.xlsx"}}
        )
        self.addCleanup(env.cleanup)
        with self.assertRaises(ConfigError):
            load_receipts(env.config())


class TestPersonAndGroup(ReceiptCase):
    def test_person_mapping(self) -> None:
        self.assertEqual(person_key("Pat", self.cfg, "x"), "Pat")
        self.assertEqual(person_key("Pat Example", self.cfg, "x"), "Pat")
        for bad in ("Patricia", "", None, "Kim"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                person_key(bad, self.cfg, "x")

    def test_category_before_provider(self) -> None:
        # A provider folder named after a speech clinic must not make OT speech.
        self.assertEqual(
            receipt_group("Occupational therapy", "OT-Kids-Speech-Clinic", self.cfg), "Physio + OT"
        )
        self.assertEqual(receipt_group("Treatment", "Downtown Chiro", self.cfg), "Chiro")
        self.assertEqual(receipt_group("Treatment", "Somewhere", self.cfg), "Other")


class TestResubmission(ReceiptCase):
    def test_same_invoice_and_person_in_later_round(self) -> None:
        self.env.add_rows(
            1,
            [
                ["2026-10-03", "Pat", "Chiro", "X", "INV-9", "80"],
                ["2026-10-04", "Pat", "Chiro", "X", "", "80"],
            ],
        )
        self.env.add_rows(
            2,
            [
                ["2026-10-03", "Pat", "Chiro", "X", "INV-9", "80"],
                ["2026-10-03", "Sam", "Chiro", "X", "INV-8", "80"],
            ],
        )
        self.env.add_rows(3, [["2026-10-03", "Sam", "Chiro", "X", "INV-9", "80"]])  # other person
        rs = load_receipts(self.cfg).receipts
        by = {(r.round, r.person, r.invoice): r.resub_in for r in rs}
        self.assertEqual(by[(1, "Pat", "INV-9")], 2)
        self.assertIsNone(by[(2, "Pat", "INV-9")])
        self.assertIsNone(by[(1, "Pat", "")])
        self.assertIsNone(by[(2, "Sam", "INV-8")])


if __name__ == "__main__":
    unittest.main()
