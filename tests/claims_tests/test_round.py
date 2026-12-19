"""claims.round: round.yaml validation, grouping, and reconcile reading it."""

from __future__ import annotations

import os
import unittest
from decimal import Decimal
from typing import Any

from claims.receipts import load_receipts
from claims.round import (
    check_grouping,
    effective_forms,
    load_round_file,
)
from core.cli_errors import ConfigError
from tests.claims_tests.form_fixtures import BuildEnv, receipt_entry

# Values that must never appear in an error message.
SENTINEL_NAME = "Zelda Secretname"
SENTINEL_AMOUNT = "987.654"


class RoundCase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = BuildEnv()
        self.addCleanup(self.env.cleanup)
        self.env.receipt("Receipts/pat-1.pdf")
        self.dir = self.env.round_dir(1)

    def load(self, receipts: list[dict[str, Any]] | None = None, **top: Any):
        self.env.write_round([receipt_entry()] if receipts is None else receipts, **top)
        cfg = self.env.config()
        return load_round_file(cfg.rounds[1], cfg)

    def assert_error(
        self, contains: str, receipts: list[dict[str, Any]] | None = None, **top: Any
    ) -> str:
        with self.assertRaises(ConfigError) as ctx:
            self.load(receipts, **top)
        msg = str(ctx.exception)
        self.assertIn(contains, msg)
        self.assertIn("round.yaml", msg)
        for sentinel in (SENTINEL_NAME, SENTINEL_AMOUNT, "Zelda"):
            self.assertNotIn(sentinel, msg)
        return msg


class TestValid(RoundCase):
    def test_parses_exact_decimal_and_absolute_file(self) -> None:
        rf = self.load([receipt_entry(amount="85.1", invoice="0123")])
        r = rf.receipts[0]
        self.assertEqual(r.amount, Decimal("85.10"))
        self.assertEqual(r.invoice, "0123")
        self.assertEqual(r.file, (self.dir / "Receipts/pat-1.pdf").resolve())
        self.assertEqual((rf.number, rf.signed.isoformat()), (1, "2026-12-20"))
        self.assertEqual(rf.warnings, [])

    def test_unquoted_yaml_scalars_keep_their_text(self) -> None:
        path = self.dir / "round.yaml"
        path.write_text(
            "round: 1\nsigned: 2026-12-20\nreceipts:\n"
            "  - {date: 2026-11-02, person: Pat, category: Chiro, provider: X, invoice: 0123,"
            " amount: 85.10, file: Receipts/pat-1.pdf}\n"
        )
        cfg = self.env.config()
        r = load_round_file(cfg.rounds[1], cfg).receipts[0]
        self.assertEqual((r.invoice, r.amount), ("0123", Decimal("85.10")))

    def test_person_full_name_maps_to_key(self) -> None:
        rf = self.load([receipt_entry(person="Pat Example")])
        self.assertEqual(rf.receipts[0].person, "Pat")

    def test_same_invoice_for_different_people_is_accepted(self) -> None:
        rf = self.load([receipt_entry(person="Pat"), receipt_entry(person="Sam")])
        self.assertEqual([r.person for r in rf.receipts], ["Pat", "Sam"])

    def test_same_invoice_for_different_providers_is_accepted(self) -> None:
        rf = self.load([receipt_entry(provider="Clinic A"), receipt_entry(provider="Clinic B")])
        self.assertEqual([r.provider for r in rf.receipts], ["Clinic A", "Clinic B"])

    def test_empty_invoices_may_repeat(self) -> None:
        rf = self.load([receipt_entry(invoice=""), receipt_entry(invoice="")])
        self.assertEqual(len(rf.receipts), 2)


class TestErrors(RoundCase):
    def test_unknown_top_key(self) -> None:
        self.assert_error("top level: unknown key(s): extra", extra="x")

    def test_missing_signed(self) -> None:
        self.env.write_round([receipt_entry()])
        path = self.dir / "round.yaml"
        path.write_text(path.read_text().replace("signed: '2026-12-20'\n", ""))
        cfg = self.env.config()
        with self.assertRaises(ConfigError) as ctx:
            load_round_file(cfg.rounds[1], cfg)
        self.assertIn("missing required key 'signed'", str(ctx.exception))

    def test_round_number_must_match(self) -> None:
        self.env.write_round([receipt_entry()], rnd=1)
        path = self.dir / "round.yaml"
        path.write_text(path.read_text().replace("round: 1", "round: 2"))
        cfg = self.env.config()
        with self.assertRaises(ConfigError) as ctx:
            load_round_file(cfg.rounds[1], cfg)
        self.assertIn("round: does not match rounds.1", str(ctx.exception))

    def test_bad_signed_date(self) -> None:
        self.assert_error("signed: expected a YYYY-MM-DD date", signed="20/12/2026")

    def test_bad_receipt_date(self) -> None:
        self.assert_error(
            "receipts[1].date: expected a YYYY-MM-DD",
            [receipt_entry(), receipt_entry(invoice="2", date="2026-13-01")],
        )

    def test_amount_rules(self) -> None:
        for amount, msg in (
            ("0", "must be greater than 0"),
            ("-5.00", "must be greater than 0"),
            (SENTINEL_AMOUNT, "at most 2 decimals"),
            ("eighty", "expected a number"),
            ("NaN", "expected a number"),
        ):
            with self.subTest(amount=amount):
                self.assert_error(f"receipts[0].amount: {msg}", [receipt_entry(amount=amount)])

    def test_duplicate_invoice(self) -> None:
        self.assert_error(
            "receipts[1].invoice: duplicate of receipts[0] (same provider, invoice and person)",
            [receipt_entry(), receipt_entry(date="2026-11-03")],
        )

    def test_unknown_person_is_not_echoed(self) -> None:
        self.assert_error(
            "receipts[0].person: unknown person", [receipt_entry(person=SENTINEL_NAME)]
        )

    def test_unknown_receipt_key(self) -> None:
        self.assert_error("receipts[0]: unknown key(s): note", [receipt_entry(note="x")])

    def test_missing_required_receipt_field(self) -> None:
        entry = receipt_entry()
        del entry["provider"]
        self.assert_error("receipts[0].provider: expected a non-empty value", [entry])

    def test_file_missing(self) -> None:
        self.assert_error(
            "receipts[0].file: file not found", [receipt_entry(file="Receipts/nope.pdf")]
        )

    def test_relative_file_may_not_escape(self) -> None:
        outside = self.env.root / "elsewhere.pdf"
        outside.write_bytes(b"%PDF")
        self.assert_error(
            "receipts[0].file: relative path must not leave",
            [receipt_entry(file="../../elsewhere.pdf")],
        )

    def test_relative_symlink_out_of_round_dir_is_refused(self) -> None:
        outside = self.env.root / "elsewhere.pdf"
        outside.write_bytes(b"%PDF")
        os.symlink(outside, self.dir / "Receipts/link.pdf")
        self.assert_error(
            "resolves outside the round folder", [receipt_entry(file="Receipts/link.pdf")]
        )

    def test_receipts_must_be_a_list(self) -> None:
        (self.dir / "round.yaml").write_text("round: 1\nsigned: 2026-12-20\nreceipts: {a: b}\n")
        cfg = self.env.config()
        with self.assertRaises(ConfigError) as ctx:
            load_round_file(cfg.rounds[1], cfg)
        self.assertIn("receipts: expected a list", str(ctx.exception))


class TestOutsideWarning(RoundCase):
    def test_absolute_file_outside_round_dir_warns(self) -> None:
        outside = self.env.root / "intake" / "scan.pdf"
        outside.parent.mkdir()
        outside.write_bytes(b"%PDF")
        rf = self.load([receipt_entry(file=str(outside))])
        self.assertEqual(rf.receipts[0].file, outside.resolve())
        self.assertEqual(len(rf.warnings), 1)
        self.assertIn("receipts[0].file: not archived in the round folder", rf.warnings[0])

    def test_absolute_file_inside_round_dir_does_not_warn(self) -> None:
        rf = self.load([receipt_entry(file=str(self.dir / "Receipts/pat-1.pdf"))])
        self.assertEqual(rf.warnings, [])


class TestGrouping(RoundCase):
    def test_round_override_replaces_config_grouping(self) -> None:
        rf = self.load(forms={"everyone": ["Pat", "Sam", "Lee"]})
        self.assertEqual(
            effective_forms(rf, self.env.config()), {"everyone": ("Pat", "Sam", "Lee")}
        )

    def test_config_grouping_used_without_override(self) -> None:
        rf = self.load()
        self.assertEqual(
            effective_forms(rf, self.env.config()), {"pat_sam": ("Pat", "Sam"), "lee": ("Lee",)}
        )

    def test_person_with_receipts_on_no_form(self) -> None:
        rf = self.load(forms={"sam_only": ["Sam"]})
        with self.assertRaises(ConfigError) as ctx:
            check_grouping(rf, effective_forms(rf, self.env.config()))
        self.assertIn("receipts[0].person: not on any claim form", str(ctx.exception))

    def test_person_on_two_forms_in_override(self) -> None:
        self.assert_error(
            "forms.b[0]: person already on form 'a'", forms={"a": ["Pat"], "b": ["Pat"]}
        )

    def test_unknown_person_in_override(self) -> None:
        self.assert_error("forms.a[0]: unknown person", forms={"a": [SENTINEL_NAME]})

    def test_no_grouping_at_all(self) -> None:
        env = BuildEnv(claim_form=None)
        self.addCleanup(env.cleanup)
        env.receipt("Receipts/pat-1.pdf")
        env.write_round([receipt_entry()])
        cfg = env.config()
        rf = load_round_file(cfg.rounds[1], cfg)
        with self.assertRaises(ConfigError) as ctx:
            check_grouping(rf, effective_forms(rf, cfg))
        self.assertIn("no claim-form grouping", str(ctx.exception))


class TestReconcileReadsRoundFile(RoundCase):
    def test_round_yaml_wins_over_rows_csv(self) -> None:
        self.env.add_rows(1, [["2026-10-03", "Sam", "Physio", "Other Clinic", "INV-9", "10.00"]])
        self.env.write_round([receipt_entry(amount="85.10")])
        rs = load_receipts(self.env.config())
        self.assertEqual(
            [(r.person, r.invoice, r.amount, r.group) for r in rs.receipts],
            [("Pat", "1001", 85.10, "Chiro")],
        )

    def test_rows_csv_still_used_without_round_yaml(self) -> None:
        self.env.add_rows(1, [["2026-10-03", "Sam", "Physio", "Other Clinic", "INV-9", "10.00"]])
        rs = load_receipts(self.env.config())
        self.assertEqual([r.invoice for r in rs.receipts], ["INV-9"])

    def test_reconcile_survives_a_missing_receipt_file(self) -> None:
        self.env.write_round([receipt_entry()])
        (self.dir / "Receipts/pat-1.pdf").unlink()
        rs = load_receipts(self.env.config())
        self.assertEqual([r.invoice for r in rs.receipts], ["1001"])

    def test_reconcile_does_not_repeat_the_not_archived_warning(self) -> None:
        outside = self.env.root / "scan.pdf"
        outside.write_bytes(b"%PDF")
        self.env.write_round([receipt_entry(file=str(outside))])
        rs = load_receipts(self.env.config())
        self.assertFalse(any("not archived" in w for w in rs.warnings))

    def test_build_path_still_requires_the_file(self) -> None:
        self.env.write_round([receipt_entry()])
        (self.dir / "Receipts/pat-1.pdf").unlink()
        cfg = self.env.config()
        with self.assertRaises(ConfigError) as ctx:
            load_round_file(cfg.rounds[1], cfg)
        self.assertIn("receipts[0].file: file not found", str(ctx.exception))
        self.assertEqual(load_round_file(cfg.rounds[1], cfg, check_files=False).warnings, [])

    def test_resubmission_marked_across_round_yaml_rounds(self) -> None:
        self.env.write_round([receipt_entry()])
        self.env.receipt("Receipts/pat-1.pdf", rnd=2)
        self.env.write_round([receipt_entry()], rnd=2)
        rs = load_receipts(self.env.config())
        first = next(r for r in rs.receipts if r.round == 1)
        self.assertEqual(first.resub_in, 2)


if __name__ == "__main__":
    unittest.main()
