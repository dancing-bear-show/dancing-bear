"""claims round from-legacy: round.yaml from a legacy xlsx or rows.csv (+ --intake)."""

from __future__ import annotations

import contextlib
import io
import json
import stat
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl

from claims.cli import main
from claims.legacy import from_legacy
from claims.round import load_round_file
from core.cli_errors import ConfigError, UsageError
from tests.claims_tests.form_fixtures import FORM_PEOPLE, BuildEnv, write_receipt

XLSX_HEADER = ["Date", "Person", "Category", "Provider", "Invoice", "Amount ($)", "Form", "File"]


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class LegacyCase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = BuildEnv()
        self.addCleanup(self.env.cleanup)
        self.dir = self.env.round_dir(1)
        self.dir.mkdir(parents=True)

    def xlsx(self, rows: list[list], header: list[str] = XLSX_HEADER) -> Path:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Receipts"
        ws.append(header)
        for r in rows:
            ws.append(r)
        path = self.dir / "claims.xlsx"
        wb.save(path)
        return path

    def _round_file(self):
        cfg = self.env.config()
        return load_round_file(cfg.rounds[1], cfg)


class TestFromXlsx(LegacyCase):
    def setUp(self) -> None:
        super().setUp()
        self.env.receipt("Receipts/pat-1.pdf")
        self.env.receipt("Receipts/sam-1.pdf")
        self.xlsx(
            [
                [datetime(2026, 11, 2), "Pat Example", "Chiropractic", "Example Clinic", "0123", 85.0, "pat_sam", "Receipts/pat-1.pdf"],
                [date(2026, 11, 3), "Sam", "Physio", "Other Clinic", "77", 45.5, "pat_sam", "Receipts/sam-1.pdf"],
                [None, None, None, None, None, "TOTAL", None, None],
                [None, "TOTAL", None, None, None, 130.5, None, None],
            ]
        )  # fmt: skip

    def test_writes_round_yaml_from_receipts_sheet(self) -> None:
        result = from_legacy(self.env.config(), 1)
        path = self.dir / "round.yaml"
        self.assertEqual(result.path, str(path))
        self.assertEqual(result.receipts, 2)
        self.assertEqual(result.signed, "2026-10-01")  # rounds.1.mailed
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        rf = self._round_file()
        self.assertEqual(
            [(r.person, r.invoice, r.amount, r.file.name) for r in rf.receipts],
            [
                ("Pat", "0123", Decimal("85.00"), "pat-1.pdf"),
                ("Sam", "77", Decimal("45.50"), "sam-1.pdf"),
            ],
        )
        text = path.read_text()
        self.assertIn("amount: 85.00", text)
        self.assertIn("file: Receipts/pat-1.pdf", text)

    def test_refuses_overwrite_without_force(self) -> None:
        from_legacy(self.env.config(), 1)
        path = self.dir / "round.yaml"
        path.write_text("# hand edited\n")
        with self.assertRaises(UsageError) as ctx:
            from_legacy(self.env.config(), 1)
        self.assertIn("--force", str(ctx.exception))
        self.assertEqual(path.read_text(), "# hand edited\n")
        from_legacy(self.env.config(), 1, force=True)
        self.assertIn("receipts:", path.read_text())

    def test_signed_flag_overrides_mailed(self) -> None:
        result = from_legacy(self.env.config(), 1, signed=date(2026, 12, 1))
        self.assertEqual(self._round_file().signed, date(2026, 12, 1))
        self.assertEqual(result.signed, "2026-12-01")

    def test_cli(self) -> None:
        rc, out, _ = run("round", "from-legacy", "1", "--config", str(self.env.config_path))
        self.assertEqual(rc, 0)
        self.assertIn("2 receipts, signed 2026-10-01 (from claims.xlsx)", out)
        rc, out, err = run(
            "round", "from-legacy", "1", "--format", "json", "--config", str(self.env.config_path)
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("--force", err)
        rc, out, _ = run(
            "round",
            "from-legacy",
            "1",
            "--force",
            "--format",
            "json",
            "--config",
            str(self.env.config_path),
        )
        self.assertEqual(json.loads(out)["receipts"], 2)


class TestXlsxErrors(LegacyCase):
    def test_missing_file_column(self) -> None:
        self.xlsx([], header=XLSX_HEADER[:-1])
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1)
        self.assertIn("missing column(s): file", str(ctx.exception))

    def test_empty_file_cell(self) -> None:
        self.xlsx([[date(2026, 11, 2), "Pat", "Chiro", "X", "1", 85.0, "f", None]])
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1)
        self.assertIn("row 2: File is empty", str(ctx.exception))

    def test_receipt_file_missing_writes_nothing(self) -> None:
        self.xlsx([[date(2026, 11, 2), "Pat", "Chiro", "X", "1", 85.0, "f", "Receipts/gone.pdf"]])
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1)
        self.assertIn("receipts[0].file: file not found", str(ctx.exception))
        self.assertFalse((self.dir / "round.yaml").exists())

    def test_amount_with_three_decimals(self) -> None:
        self.env.receipt("Receipts/pat-1.pdf")
        self.xlsx(
            [[date(2026, 11, 2), "Pat", "Chiro", "X", "1", 85.125, "f", "Receipts/pat-1.pdf"]]
        )
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1)
        self.assertIn("at most 2 decimals", str(ctx.exception))

    def test_no_legacy_source(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1)
        self.assertIn("no rows.csv or xlsx", str(ctx.exception))

    def test_no_mailed_and_no_signed(self) -> None:
        self.env.round_dir(3).mkdir(parents=True)
        with self.assertRaises(UsageError) as ctx:
            from_legacy(self.env.config(), 3)
        self.assertIn("--signed", str(ctx.exception))

    def test_unconfigured_round(self) -> None:
        with self.assertRaises(ConfigError):
            from_legacy(self.env.config(), 9)


class TestFromCsv(LegacyCase):
    def setUp(self) -> None:
        super().setUp()
        self.intake = self.env.root / "intake"
        write_receipt(self.intake / "scan-pat.pdf")
        self.env.add_rows(
            1,
            [
                [
                    "2026-11-02",
                    "Pat",
                    "Chiropractic",
                    "Example Clinic",
                    "1001",
                    "85.00",
                    "scan-pat.pdf",
                    "a",
                ]
            ],
        )

    ARCHIVED = "Receipts/Example Clinic/Pat/receipt-2026-11-02a.pdf"

    def test_archives_into_the_round_folder_and_keeps_originals(self) -> None:
        src = self.intake / "scan-pat.pdf"
        result = from_legacy(self.env.config(), 1, intake=self.intake)
        rf = self._round_file()
        dst = self.dir / self.ARCHIVED
        self.assertEqual(rf.receipts[0].file, dst.resolve())
        self.assertEqual(rf.receipts[0].amount, Decimal("85.00"))
        self.assertEqual(dst.read_bytes(), src.read_bytes())
        self.assertEqual(stat.S_IMODE(dst.stat().st_mode), 0o600)
        self.assertTrue(src.exists(), "copy is the default; the original stays")
        self.assertEqual(result.warnings, [])
        self.assertEqual((result.archived, result.reused, result.moved), (1, 0, 0))

    def test_move_removes_only_the_used_intake_files(self) -> None:
        unrelated = write_receipt(self.intake / "not-in-this-round.pdf", tag="other")
        result = from_legacy(self.env.config(), 1, intake=self.intake, move=True)
        self.assertFalse((self.intake / "scan-pat.pdf").exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue((self.dir / self.ARCHIVED).is_file())
        self.assertEqual(result.moved, 1)

    def test_rerun_reuses_an_identical_archived_copy(self) -> None:
        from_legacy(self.env.config(), 1, intake=self.intake)
        result = from_legacy(self.env.config(), 1, intake=self.intake, force=True, move=True)
        self.assertEqual((result.archived, result.reused, result.moved), (0, 1, 1))

    def test_different_file_at_the_archive_path_refuses_before_writing(self) -> None:
        dst = write_receipt(self.dir / self.ARCHIVED, tag="someone-else")
        before = dst.read_bytes()
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1, intake=self.intake, move=True)
        self.assertIn("already exists with different content", str(ctx.exception))
        self.assertEqual(dst.read_bytes(), before)
        self.assertTrue((self.intake / "scan-pat.pdf").exists())
        self.assertFalse((self.dir / "round.yaml").exists())

    def test_invalid_row_copies_and_moves_nothing(self) -> None:
        self.env.add_rows(
            1, [["2026-11-02", "Pat", "Chiro", "Example Clinic", "1", "-5", "scan-pat.pdf"]]
        )
        with self.assertRaises(ConfigError):
            from_legacy(self.env.config(), 1, intake=self.intake, move=True)
        self.assertFalse((self.dir / "Receipts").exists())
        self.assertTrue((self.intake / "scan-pat.pdf").exists())

    def test_at_suffix_rows_share_one_archived_file(self) -> None:
        row = ["2026-11-02", "Pat", "Chiro", "Example Clinic"]
        self.env.add_rows(
            1,
            [
                [*row, "1001", "40.00", "scan-pat.pdf", "@two-invoices"],
                [*row, "1002", "45.00", "scan-pat.pdf", "@two-invoices"],
            ],
        )
        result = from_legacy(self.env.config(), 1, intake=self.intake, move=True)
        files = {r.file for r in self._round_file().receipts}
        self.assertEqual(
            files, {(self.dir / "Receipts/Example Clinic/Pat/receipt-two-invoices.pdf").resolve()}
        )
        self.assertEqual((result.archived, result.moved), (1, 1))

    def test_receipts_dir_names_the_person_folder(self) -> None:
        people = {k: dict(v) for k, v in FORM_PEOPLE.items()}
        people["Pat"]["receipts_dir"] = "Pat-Example"
        env = BuildEnv(people=people)
        self.addCleanup(env.cleanup)
        write_receipt(env.root / "intake" / "scan.pdf")
        env.add_rows(
            1, [["2026-11-02", "Pat", "Chiro", "Example Clinic", "1", "85.00", "scan.pdf"]]
        )
        from_legacy(env.config(), 1, intake=env.root / "intake")
        self.assertTrue(
            (
                env.round_dir(1) / "Receipts/Example Clinic/Pat-Example/receipt-2026-11-02.pdf"
            ).is_file()
        )

    def test_provider_that_is_not_a_folder_name_is_rejected(self) -> None:
        self.env.add_rows(1, [["2026-11-02", "Pat", "Chiro", "../x", "1", "85.00", "scan-pat.pdf"]])
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1, intake=self.intake)
        self.assertIn("provider is not usable as a folder name", str(ctx.exception))
        self.assertFalse((self.dir / "round.yaml").exists())

    def test_source_outside_intake_is_rejected_and_nothing_is_removed(self) -> None:
        outside = write_receipt(self.env.root / "elsewhere" / "x.pdf", tag="outside")
        for source in ("../elsewhere/x.pdf", str(outside)):
            with self.subTest(source=source):
                self.env.add_rows(
                    1, [["2026-11-02", "Pat", "Chiro", "Example Clinic", "1", "85.00", source]]
                )
                with self.assertRaises(ConfigError) as ctx:
                    from_legacy(self.env.config(), 1, intake=self.intake, move=True)
                self.assertIn("source resolves outside the --intake folder", str(ctx.exception))
                self.assertTrue(outside.exists())
                self.assertFalse((self.dir / "round.yaml").exists())

    def test_move_without_intake_is_a_usage_error(self) -> None:
        with self.assertRaises(UsageError) as ctx:
            from_legacy(self.env.config(), 1, move=True)
        self.assertIn("--move needs --intake", str(ctx.exception))

    def test_cli_move_reports_the_archive(self) -> None:
        rc, out, _ = run(
            "round",
            "from-legacy",
            "1",
            "--intake",
            str(self.intake),
            "--signed",
            "2026-12-20",
            "--move",
            "--config",
            str(self.env.config_path),
        )
        self.assertEqual(rc, 0)
        self.assertIn("receipts: 1 archived, 0 already there, 1 intake files removed", out)

    def test_without_intake_is_a_usage_error(self) -> None:
        with self.assertRaises(UsageError) as ctx:
            from_legacy(self.env.config(), 1)
        self.assertIn("--intake", str(ctx.exception))
        self.assertFalse((self.dir / "round.yaml").exists())

    def test_cli_rejects_missing_intake_dir(self) -> None:
        rc, _, err = run(
            "round",
            "from-legacy",
            "1",
            "--intake",
            str(self.env.root / "nope"),
            "--config",
            str(self.env.config_path),
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("--intake is not a directory", err)

    def test_empty_source_column(self) -> None:
        self.env.add_rows(1, [["2026-11-02", "Pat", "Chiro", "X", "1", "85.00", "", ""]])
        with self.assertRaises(ConfigError) as ctx:
            from_legacy(self.env.config(), 1, intake=self.intake)
        self.assertIn("source is empty", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
