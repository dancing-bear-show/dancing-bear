"""claims build-round: fills, packets, summary workbook, staging and swap, dry run."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import unittest
import unittest.mock as mock
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl

from claims.build import build_round
from claims.cli import main
from claims.swap import MANIFEST
from core.cli_errors import CLIError, ConfigError
from tests.claims_tests.form_fixtures import (
    CLAIM_FORM,
    FORM_PEOPLE,
    BuildEnv,
    form_row,
    page_texts,
    receipt_entry,
    snapshot,
)
from tests.forms_tests.fixtures_read import text_values

NOW = datetime(2026, 12, 20, 9, 30)
CLAIM = "claim_2026_pat_sam.pdf"
PACKET = "COMPLETE_claim_pat_sam.pdf"
SUMMARY = "claims_2026-1.xlsx"
BIG = "1234567890123456789.00"  # too wide for the amount widget


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class BuildCase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = self.make_env()
        self.addCleanup(self.env.cleanup)
        self.dir = self.env.round_dir(1)

    def make_env(self, **overrides: Any) -> BuildEnv:
        return BuildEnv(**overrides)

    def _standard_round(self) -> Path:
        """Pat: two receipts on one shared file plus one more; Sam: one 2-page receipt.

        Sam's receipt is dated first and Pat's are listed out of date order, so
        the packet order (people in group order, then date) is observable.
        """
        self.env.receipt("Receipts/pat-shared.pdf", tag="pat-shared")
        self.env.receipt("Receipts/pat-late.pdf", tag="pat-late")
        self.env.receipt("Receipts/sam.pdf", pages=2, tag="sam")
        return self.env.write_round(
            [
                receipt_entry(date="2026-11-20", invoice="1003", amount="30.25", file="Receipts/pat-late.pdf"),
                receipt_entry(date="2026-11-02", invoice="1001", amount="85.00", file="Receipts/pat-shared.pdf"),
                receipt_entry(date="2026-11-02", invoice="1002", amount="40.00", file="Receipts/pat-shared.pdf",
                              category="Massage"),
                receipt_entry(date="2026-10-01", person="Sam", invoice="2001", amount="45.50",
                              file="Receipts/sam.pdf", category="Physio"),
            ]
        )  # fmt: skip

    def build(self, **kw: Any):
        return build_round(self.env.config(), 1, now=kw.pop("now", NOW), **kw)


class TestBuildEndToEnd(BuildCase):
    def setUp(self) -> None:
        super().setUp()
        self._standard_round()
        self.result = self.build()

    def test_claim_values_read_back(self) -> None:
        values = text_values(self.dir / CLAIM)
        self.assertEqual(
            {k: values[k] for k in ("member_id", "total", "signed")},
            {"member_id": "A123", "total": "200.75", "signed": "2026-12-20"},
        )
        self.assertEqual(
            [values[f"{c}_1"] for c in ("last", "first", "rel", "dob", "amount")],
            ["Example", "Pat", "Self", "1980-01-02", "155.25"],
        )
        self.assertEqual([values["first_2"], values["amount_2"]], ["Sam", "45.50"])
        self.assertEqual([values["first_3"], values["amount_3"]], ["", ""])
        self.assertEqual(text_values(self.dir / PACKET)["total"], "200.75")

    def test_claim_has_no_attachments(self) -> None:
        self.assertEqual(len(page_texts(self.dir / CLAIM)), 1)

    def test_packet_pages_order_and_distinct_files(self) -> None:
        texts = page_texts(self.dir / PACKET)
        # form page + pat-shared (once, despite two receipts) + pat-late + sam x2
        self.assertEqual(len(texts), 1 + 1 + 1 + 2)
        self.assertEqual(
            texts[1:],
            [
                "attachment pat-shared page 1",
                "attachment pat-late page 1",
                "attachment sam page 1",
                "attachment sam page 2",
            ],
        )
        form = self.result.forms[0]
        self.assertEqual((form.form_pages, form.packet_pages), (1, 5))

    def test_lee_form_skipped_and_totals(self) -> None:
        self.assertEqual([f.key for f in self.result.forms], ["pat_sam"])
        self.assertEqual(self.result.skipped, ["lee"])
        self.assertEqual(str(self.result.total), "200.75")
        self.assertFalse(list(self.dir.glob("*lee*")))

    def test_summary_workbook(self) -> None:
        wb = openpyxl.load_workbook(self.dir / SUMMARY)
        self.assertEqual(wb.sheetnames, ["Receipts", "By Person", "By Category"])
        rows = list(wb["Receipts"].iter_rows(values_only=True))
        self.assertEqual(
            list(rows[0]),
            ["Date", "Person", "Category", "Provider", "Invoice", "Amount", "Form", "File"],
        )
        self.assertEqual([r[4] for r in rows[1:-1]], ["1001", "1002", "1003", "2001"])
        self.assertEqual(rows[1][6:], ("pat_sam", "Receipts/pat-shared.pdf"))
        self.assertEqual(rows[-1][0], "TOTAL")
        self.assertEqual(rows[-1][5], "=SUM(F2:F5)")
        by_person = list(wb["By Person"].iter_rows(values_only=True))
        self.assertEqual(by_person[0], ("Person", "Amount", "Receipts"))
        self.assertEqual([tuple(r) for r in by_person[1:3]], [("Pat", 155.25, 3), ("Sam", 45.5, 1)])
        self.assertEqual(by_person[3], ("TOTAL", "=SUM(B2:B3)", "=SUM(C2:C3)"))
        by_cat = [r[0] for r in wb["By Category"].iter_rows(values_only=True)]
        self.assertEqual(by_cat, ["Category", "Chiropractic", "Massage", "Physio", "TOTAL"])
        self.assertEqual(len(wb["By Person"]._charts), 1)
        self.assertEqual(len(wb["By Category"]._charts), 1)

    def test_generated_files_private_and_in_manifest(self) -> None:
        manifest = json.loads((self.dir / MANIFEST).read_text())
        expected = [
            CLAIM,
            CLAIM + ".forms.json",
            "claim_2026_pat_sam.fill.yaml",
            PACKET,
            PACKET + ".forms.json",
            "COMPLETE_claim_pat_sam.fill.yaml",
            SUMMARY,
        ]
        self.assertEqual(manifest["files"], expected)
        self.assertEqual(manifest["round"], 1)
        for name in [*expected, MANIFEST]:
            self.assertEqual(mode(self.dir / name), 0o600, name)

    def test_fill_yaml_is_auditable(self) -> None:
        import yaml

        fill = yaml.safe_load((self.dir / "COMPLETE_claim_pat_sam.fill.yaml").read_text())
        self.assertEqual(fill["values"]["total"], "200.75")
        self.assertEqual([r["amount"] for r in fill["tables"]["claimants"]], ["155.25", "45.50"])
        self.assertEqual(len(fill["attachments"]), 3)
        claim = yaml.safe_load((self.dir / "claim_2026_pat_sam.fill.yaml").read_text())
        self.assertNotIn("attachments", claim)

    def test_no_staging_left_behind(self) -> None:
        leftovers = [
            p.name for p in self.dir.parent.iterdir() if p.name.startswith(".round-1.build-")
        ]
        self.assertEqual(leftovers, [])


class TestRebuild(BuildCase):
    def setUp(self) -> None:
        super().setUp()
        self.round_file = self._standard_round()
        self.build()

    def inputs(self) -> dict[str, bytes | None]:
        snap = snapshot(self.dir)
        return {k: v for k, v in snap.items() if k == "round.yaml" or k.startswith("Receipts")}

    def test_previous_outputs_zipped_and_replaced(self) -> None:
        old_claim = (self.dir / CLAIM).read_bytes()
        before = self.inputs()
        text = self.round_file.read_text().replace("'30.25'", "'31.25'")
        self.round_file.write_text(text)
        before["round.yaml"] = text.encode()
        result = self.build()
        archive = self.dir.parent / "round-1-as-of-2026-12-20-0930.zip"
        self.assertEqual(result.archive, str(archive))
        self.assertEqual(mode(archive), 0o600)
        with zipfile.ZipFile(archive) as zf:
            self.assertIn(CLAIM, zf.namelist())
            self.assertEqual(zf.read(CLAIM), old_claim)
            self.assertNotIn("round.yaml", zf.namelist())
        self.assertEqual(text_values(self.dir / CLAIM)["total"], "201.75")
        self.assertEqual(self.inputs(), before)

    def test_archive_name_never_overwritten(self) -> None:
        self.build()
        self.build()
        names = sorted(p.name for p in self.dir.parent.glob("*.zip"))
        self.assertEqual(
            names, ["round-1-as-of-2026-12-20-0930-2.zip", "round-1-as-of-2026-12-20-0930.zip"]
        )

    def test_stale_output_of_removed_form_is_archived_and_removed(self) -> None:
        lines = [receipt_entry(person="Sam", invoice="2001", file="Receipts/sam.pdf")]
        self.env.write_round(lines, forms={"sam_only": ["Sam"]})
        self.build()
        self.assertFalse((self.dir / CLAIM).exists())
        self.assertTrue((self.dir / "claim_2026_sam_only.pdf").exists())
        self.assertTrue((self.dir / "Receipts/pat-late.pdf").exists())

    def assert_failure_leaves_round_untouched(
        self, receipts: list[dict[str, Any]], code: str
    ) -> None:
        self.env.write_round(receipts)
        before = snapshot(self.dir)
        parent_before = sorted(p.name for p in self.dir.parent.iterdir())
        with self.assertRaises(CLIError) as ctx:
            self.build()
        self.assertIn(code, str(ctx.exception))
        self.assertEqual(snapshot(self.dir), before)
        self.assertEqual(sorted(p.name for p in self.dir.parent.iterdir()), parent_before)

    def test_receipt_that_is_not_a_pdf_fails_whole_round(self) -> None:
        (self.dir / "Receipts/not-a-pdf.pdf").write_text("plain text")
        self.assert_failure_leaves_round_untouched(
            [
                receipt_entry(invoice="1001", file="Receipts/pat-shared.pdf"),
                receipt_entry(invoice="9", person="Sam", file="Receipts/not-a-pdf.pdf"),
            ],
            "E_ATTACHMENT_MISSING",
        )

    def test_value_that_does_not_fit_fails_whole_round(self) -> None:
        self.assert_failure_leaves_round_untouched(
            [receipt_entry(amount=BIG, file="Receipts/pat-shared.pdf")], "pat_sam claim"
        )

    def test_failure_message_never_echoes_values(self) -> None:
        self.env.write_round([receipt_entry(amount=BIG, file="Receipts/pat-shared.pdf")])
        with self.assertRaises(CLIError) as ctx:
            self.build()
        self.assertNotIn(BIG[:9], str(ctx.exception))
        self.assertNotIn("Example", str(ctx.exception))


class TestTooLongName(BuildCase):
    def make_env(self, **overrides: Any) -> BuildEnv:
        people = dict(FORM_PEOPLE)
        people["Pat"] = {
            **people["Pat"],
            "form_row": form_row("Exampleexamplelong", "Pat", "Self", "1980-01-02"),
        }
        return BuildEnv(people=people)

    def test_name_longer_than_field_fails_and_writes_nothing(self) -> None:
        self.env.receipt("Receipts/pat-1.pdf")
        self.env.write_round([receipt_entry()])
        before = snapshot(self.env.root)
        with self.assertRaises(CLIError) as ctx:
            self.build()
        self.assertIn("claimants[1].last_name", str(ctx.exception))
        self.assertNotIn("Exampleexamplelong", str(ctx.exception))
        self.assertEqual(snapshot(self.env.root), before)


class TestDryRun(BuildCase):
    def test_writes_nothing_and_counts_pages(self) -> None:
        self._standard_round()
        before = snapshot(self.env.root)
        result = self.build(dry_run=True)
        self.assertEqual(snapshot(self.env.root), before)
        self.assertTrue(result.dry_run)
        self.assertEqual((result.forms[0].form_pages, result.forms[0].packet_pages), (1, 5))
        self.assertIsNone(result.archive)

    def test_reports_fill_errors(self) -> None:
        self.env.receipt("Receipts/pat-1.pdf")
        self.env.write_round([receipt_entry(amount=BIG)])
        before = snapshot(self.env.root)
        with self.assertRaises(CLIError):
            self.build(dry_run=True)
        self.assertEqual(snapshot(self.env.root), before)

    def test_cli_dry_run_text(self) -> None:
        self._standard_round()
        rc, out, _ = run("build-round", "1", "--dry-run", "--config", str(self.env.config_path))
        self.assertEqual(rc, 0)
        self.assertIn("would build round 1", out)
        self.assertIn("pat_sam: 2 people, 4 receipts, $200.75, packet 5 pages", out)
        self.assertIn("lee: skipped (no receipts)", out)
        self.assertIn("total: 1 forms, 4 receipts, $200.75", out)
        self.assertFalse((self.dir / MANIFEST).exists())


class TestCli(BuildCase):
    def test_json_output(self) -> None:
        self._standard_round()
        rc, out, _ = run(
            "build-round", "1", "--format", "json", "--config", str(self.env.config_path)
        )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["total"], "200.75")
        self.assertEqual(
            data["forms"][0]["people"][0], {"person": "Pat", "receipts": 3, "total": "155.25"}
        )
        self.assertEqual(data["forms"][0]["packet_pages"], 5)
        self.assertFalse(data["dry_run"])

    def test_missing_round_file_hints_from_legacy(self) -> None:
        rc, _, err = run("build-round", "1", "--config", str(self.env.config_path))
        self.assertNotEqual(rc, 0)
        self.assertIn("round.yaml not found", err)
        self.assertIn("claims round from-legacy 1", err)

    def test_unconfigured_round(self) -> None:
        rc, _, err = run("build-round", "9", "--config", str(self.env.config_path))
        self.assertNotEqual(rc, 0)
        self.assertIn("round 9 is not configured", err)


class TestGuards(BuildCase):
    def test_existing_unmanaged_file_with_output_name_is_refused(self) -> None:
        self._standard_round()
        (self.dir / CLAIM).write_text("my own file")
        before = snapshot(self.dir)
        with self.assertRaises(ConfigError) as ctx:
            self.build()
        self.assertIn("not from a previous build", str(ctx.exception))
        self.assertEqual(snapshot(self.dir), before)

    def test_manifest_naming_user_file_is_refused(self) -> None:
        self._standard_round()
        (self.dir / MANIFEST).write_text(json.dumps({"files": ["round.yaml"]}))
        before = snapshot(self.dir)
        with self.assertRaises(ConfigError):
            self.build()
        self.assertEqual(snapshot(self.dir), before)

    def test_manifest_with_path_entry_is_refused(self) -> None:
        self._standard_round()
        (self.dir / MANIFEST).write_text(json.dumps({"files": ["Receipts/sam.pdf"]}))
        with self.assertRaises(ConfigError):
            self.build()
        self.assertTrue((self.dir / "Receipts/sam.pdf").exists())

    def test_no_claim_form_configured(self) -> None:
        env = BuildEnv(claim_form=None)
        self.addCleanup(env.cleanup)
        env.write_round([])
        with self.assertRaises(ConfigError) as ctx:
            build_round(env.config(), 1)
        self.assertIn("claim_form: not configured", str(ctx.exception))

    def test_round_with_no_receipts(self) -> None:
        self.env.write_round([])
        with self.assertRaises(ConfigError) as ctx:
            self.build()
        self.assertIn("no receipts", str(ctx.exception))

    def test_spec_missing_table_column(self) -> None:
        env = BuildEnv(claim_form={**CLAIM_FORM, "amount": "paid"})
        self.addCleanup(env.cleanup)
        env.receipt("Receipts/pat-1.pdf")
        env.write_round([receipt_entry()])
        with self.assertRaises(ConfigError) as ctx:
            build_round(env.config(), 1)
        self.assertIn("claim_form.amount", str(ctx.exception))


class TestSpecDiscoveryAndExport(BuildCase):
    def make_env(self, **overrides: Any) -> BuildEnv:
        cf = {k: v for k, v in CLAIM_FORM.items() if k != "spec"}
        cf.update(form="example-claim", export={"dir": "export", "prefix": "s{round}_"})
        return BuildEnv(claim_form=cf)

    def test_form_id_found_via_forms_dir_and_outputs_exported(self) -> None:
        self._standard_round()
        env_var = {"DANCING_BEAR_FORMS_DIR": str(self.env.root / "forms")}
        with mock.patch.dict(os.environ, env_var):
            result = self.build()
        export = self.env.root / "export"
        self.assertEqual(
            sorted(p.name for p in export.iterdir()),
            sorted(f"s1_{n}" for n in (CLAIM, PACKET, SUMMARY)),
        )
        self.assertEqual(len(result.exported), 3)
        self.assertEqual((export / f"s1_{CLAIM}").read_bytes(), (self.dir / CLAIM).read_bytes())
        self.assertEqual(mode(export / f"s1_{CLAIM}"), 0o600)

    def test_export_failure_warns_and_keeps_the_build(self) -> None:
        self._standard_round()
        (self.env.root / "export").write_text("not a directory")
        env_var = {"DANCING_BEAR_FORMS_DIR": str(self.env.root / "forms")}
        with mock.patch.dict(os.environ, env_var):
            result = self.build()
        self.assertEqual(result.exported, [])
        self.assertEqual(len(result.warnings), 1)
        self.assertTrue(result.warnings[0].startswith("built; export failed: "))
        self.assertTrue((self.dir / CLAIM).is_file())


if __name__ == "__main__":
    unittest.main()
