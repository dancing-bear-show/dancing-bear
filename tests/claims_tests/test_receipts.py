"""claims.receipts: rows.csv, legacy xlsx, person mapping, grouping, resubmits."""

from __future__ import annotations

import unittest
from datetime import date, datetime
from typing import Any

import openpyxl

from claims.receipts import _read_xlsx, iso_date, load_receipts, person_key, receipt_group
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

    def test_csv_bad_date_raises_with_line(self) -> None:
        self.env.add_rows(
            1,
            [
                ["2026-10-03", "Pat", "Chiro", "X", "", "80"],
                ["2026-13-01", "Pat", "Chiro", "X", "", "80"],
            ],
        )
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("rows.csv:3", str(ctx.exception))
        self.assertIn("'2026-13-01'", str(ctx.exception))

    def test_csv_date_with_trailing_text_raises(self) -> None:
        self.env.add_rows(1, [["2026-03-07xyz", "Pat", "Chiro", "X", "", "80"]])
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("'2026-03-07xyz' is not YYYY-MM-DD", str(ctx.exception))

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
                [None, None, None, None, 420.5, "carried forward"],  # no date: counted
                [None, None, None, None, None, None],  # blank: ignored
            ],
        )
        loaded = load_receipts(self.cfg)
        rs = loaded.receipts
        self.assertEqual(len(rs), 2)
        self.assertEqual(len(loaded.warnings), 1)
        self.assertIn("skipped 1 non-empty row(s) with no date", loaded.warnings[0])
        self.assertEqual(
            (rs[0].date, rs[0].person, rs[0].invoice, rs[0].group),
            ("2026-10-03", "Pat", "4471", "Speech"),
        )
        # Word boundary: "reinvoice 99" is not an invoice reference.
        self.assertEqual(rs[1].invoice, "")

    def test_total_summary_row_is_skipped_silently(self) -> None:
        hdr = ["Date", "Person", "Category", "Provider", "Amount"]
        rows: list[list[Any]] = [
            ["2026-10-03", "Pat", "Chiro", "X", 80],
            [None, " Total ", None, None, 80],  # number amount, TOTAL in another column
            [None, None, None, "TOTAL", None],  # empty amount
        ]
        self.xlsx(1, hdr, rows)
        loaded = load_receipts(self.cfg)
        self.assertEqual([r.amount for r in loaded.receipts], [80.0])
        self.assertEqual(loaded.warnings, [])

    def test_other_dateless_row_still_warns(self) -> None:
        hdr = ["Date", "Person", "Category", "Provider", "Amount"]
        rows: list[list[Any]] = [
            ["2026-10-03", "Pat", "Chiro", "X", 80],
            [None, None, None, "TOTAL", 80],
            [None, None, None, "Totals carried", 80],  # not exactly TOTAL: counted
        ]
        self.xlsx(1, hdr, rows)
        loaded = load_receipts(self.cfg)
        self.assertEqual(len(loaded.warnings), 1)
        self.assertIn("skipped 1 non-empty row(s) with no date", loaded.warnings[0])

    def test_date_is_read_from_the_date_column_not_column_a(self) -> None:
        self.xlsx(
            1,
            ["Person", "Date", "Category", "Provider", "Amount"],
            [["Pat", "2026-10-03", "Chiro", "X", 80], [None, "2026-10-04", "Chiro", "X", 90]],
        )
        # Row 3 has an empty column A but a date: it is a receipt, and its
        # missing person is reported rather than the row being dropped.
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("row 3", str(ctx.exception))

    def test_date_with_non_numeric_amount_raises(self) -> None:
        self.xlsx(
            1,
            ["Date", "Person", "Category", "Provider", "Amount"],
            [["2026-10-05", "Sam", "Vision", "B", "n/a"]],
        )
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("row 2", str(ctx.exception))
        self.assertIn("'n/a' is not a number", str(ctx.exception))

    def test_xlsx_bad_date_raises_with_row(self) -> None:
        self.xlsx(
            1,
            ["Date", "Person", "Category", "Provider", "Amount"],
            [["10/05/2026", "Sam", "Vision", "B", 1]],
        )
        with self.assertRaises(ConfigError) as ctx:
            load_receipts(self.cfg)
        self.assertIn("round.xlsx:row 2", str(ctx.exception))
        self.assertIn("YYYY-MM-DD", str(ctx.exception))

    def test_short_row_without_invoice_or_notes_cells(self) -> None:
        class ShortRows:
            def iter_rows(self, values_only: bool = False):
                header = ("Date", "Person", "Category", "Provider", "Amount", "Invoice", "Notes")
                return iter([header, ("2026-10-03", "Pat", "Chiro", "X", 80)])

        rnd = self.cfg.rounds[1]
        rows = _read_xlsx(ShortRows(), rnd.dir / "round.xlsx", rnd, self.cfg)
        self.assertEqual([(r.amount, r.invoice) for r in rows.receipts], [(80.0, "")])

    def test_short_row_falls_back_to_notes_when_invoice_cell_is_missing(self) -> None:
        class ShortRows:
            def iter_rows(self, values_only: bool = False):
                header = ("Date", "Person", "Category", "Provider", "Amount", "Notes", "Invoice")
                return iter([header, ("2026-10-03", "Pat", "Chiro", "X", 80, "inv 22")])

        rnd = self.cfg.rounds[1]
        rows = _read_xlsx(ShortRows(), rnd.dir / "round.xlsx", rnd, self.cfg)
        self.assertEqual([r.invoice for r in rows.receipts], ["22"])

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


class TestIsoDate(unittest.TestCase):
    def test_cells_and_strict_strings(self) -> None:
        self.assertEqual(iso_date(datetime(2026, 3, 7, 9, 30), "x"), "2026-03-07")
        self.assertEqual(iso_date(date(2026, 3, 7), "x"), "2026-03-07")
        self.assertEqual(iso_date(" 2026-03-07 ", "x"), "2026-03-07")
        for bad in ("2026-03-07xyz", "2026-03-07 09:30", "20260307", "2026-W10-6", "", None):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                iso_date(bad, "x")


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

    def test_same_invoice_number_different_amount_is_not_a_resubmission(self) -> None:
        # Two clinics can both issue "1001"; the amount tells them apart.
        self.env.add_rows(1, [["2026-10-03", "Pat", "Chiro", "Clinic A", "1001", "80"]])
        self.env.add_rows(2, [["2026-10-20", "Pat", "Speech", "Clinic B", "1001", "150"]])
        rs = load_receipts(self.cfg).receipts
        self.assertEqual([r.resub_in for r in rs], [None, None])


if __name__ == "__main__":
    unittest.main()
