"""claims round sweep: sources, dedupe, intake naming, dry-run safety, apply, sweep.yaml.

Every chat name, sender and file here is invented; Gmail and WhatsApp are faked.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import stat
import unittest
from datetime import date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from claims import sweep as sweep_mod
from claims import sweep_sources
from claims.cli import main
from claims.config import load_config
from claims.config_types import SweepConfig
from claims.sweep import (
    ARCHIVED,
    BATCH,
    INTAKE,
    SWEEP_FILE,
    SWEPT,
    apply_sweep,
    guess_from_text,
    intake_name,
    plan_sweep,
)
from claims.sweep_sources import (
    FOLDER,
    GMAIL,
    WHATSAPP,
    folder_candidates,
    gmail_candidates,
    gmail_queries,
    whatsapp_candidates,
)
from core.cli_errors import ConfigError, UsageError
from core.fileutil import file_sha256
from tests.claims_tests.fixtures import base_config, write_config
from tests.claims_tests.form_fixtures import BuildEnv, receipt_entry, snapshot
from tests.fakes.gmail import FakeGmailClient
from whatsapp.search import APPLE_EPOCH_OFFSET, search_media

SINCE = datetime(2026, 12, 1)
RECENT = datetime(2026, 12, 16, 9, 30).timestamp()
OLD = datetime(2026, 11, 1, 9, 0).timestamp()
SWEEP: dict[str, Any] = {
    "whatsapp_db": "wa/ChatStorage.sqlite",
    "providers": {
        "APR": {
            "whatsapp_chats": ["Example Physio Desk"],
            "gmail_from": ["billing@physio.example.test"],
            "file_patterns": ["physio"],
        },
        "EXC": {"gmail_query": ["subject:receipt"], "file_patterns": ["^clinic"]},
    },
}


def pdf(path: Path, tag: str, when: float = RECENT) -> Path:
    """A tiny file that passes the %PDF magic check; content differs per tag."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n% " + tag.encode() + b"\n")
    os.utime(path, (when, when))
    return path


def require_sweep(case: unittest.TestCase, sweep: SweepConfig | None) -> SweepConfig:
    if sweep is None:
        case.fail("config has no sweep: section")
    return sweep


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class SweepCase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = BuildEnv(sweep=SWEEP)
        self.addCleanup(self.env.cleanup)
        self.cfg = self.env.config()
        self.inbox = self.env.root / "inbox"
        self.inbox.mkdir()
        self.round_dir = self.env.round_dir(3)
        self.intake = self.round_dir / "intake"

    def folder(self) -> list:
        return list(folder_candidates(self.inbox, SINCE, self.cfg.sweep))

    def plan(self, candidates: list | None = None):
        return plan_sweep(self.cfg, 3, SINCE, self.folder() if candidates is None else candidates)

    def sweep_cli(self, *extra: str) -> tuple[int, str, str]:
        return run(
            "round",
            "sweep",
            "3",
            "--since",
            "2026-12-01",
            "--folder",
            str(self.inbox),
            "--config",
            str(self.env.config_path),
            *extra,
        )


# ------------------------------------------------------------------ config


class TestSweepConfig(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def load(self, sweep: Any):
        return load_config(str(write_config(self.root, base_config(sweep=sweep))))

    def test_parses_providers(self) -> None:
        sweep = require_sweep(self, self.load(SWEEP).sweep)
        self.assertEqual(list(sweep.providers), ["APR", "EXC"])
        self.assertEqual(sweep.providers["APR"].whatsapp_chats, ("Example Physio Desk",))
        self.assertEqual(sweep.whatsapp_db, self.root / "wa" / "ChatStorage.sqlite")
        self.assertEqual(sweep.provider_for_file("Physio-receipt.pdf"), "APR")
        self.assertEqual(sweep.provider_for_file("clinic-1.pdf"), "EXC")
        self.assertIsNone(sweep.provider_for_file("other.pdf"))

    def test_absent_is_none(self) -> None:
        self.assertIsNone(load_config(str(write_config(self.root, base_config()))).sweep)

    def test_example_config_has_sweep(self) -> None:
        example = Path(__file__).resolve().parents[2] / "config" / "claims.example.yaml"
        cfg = load_config(str(example))
        self.assertEqual(set(cfg.sweep.providers if cfg.sweep else ()), {"APR", "EXC"})

    def test_errors(self) -> None:
        apr = {"gmail_from": ["a@example.test"]}
        cases = [
            ([], "sweep: expected a mapping"),
            ({"providers": {}}, "sweep.providers: expected a non-empty mapping"),
            ({"providers": {"APR": apr}, "extra": 1}, "sweep: unknown key(s): extra"),
            ({"providers": {"A-B": apr}}, "provider key must be 1-16 letters or digits"),
            ({"providers": {"UNK": apr}}, "reserved for unmatched files"),
            ({"providers": {"APR": {}}}, "set at least one of"),
            ({"providers": {"APR": {"fax": ["1"]}}}, "unknown key(s): fax"),
            ({"providers": {"APR": {"gmail_from": "a@x.test"}}}, "expected a non-empty list"),
            ({"providers": {"APR": {"gmail_from": ["a b"]}}}, "expected an address or domain"),
            ({"providers": {"APR": {"gmail_from": ["x) OR (y"]}}}, "expected an address"),
            ({"providers": {"APR": {"file_patterns": ["("]}}}, "invalid regex"),
            (
                {
                    "providers": {
                        "APR": {"whatsapp_chats": ["Desk"]},
                        "EXC": {"whatsapp_chats": ["desk"]},
                    }
                },
                "sweep.providers.EXC.whatsapp_chats: already listed under provider 'APR'",
            ),
            (
                {"providers": {"APR": apr, "EXC": {"gmail_from": ["A@example.test"]}}},
                "already listed under provider 'APR'",
            ),
        ]
        for sweep, msg in cases:
            with self.subTest(msg=msg), self.assertRaises(ConfigError) as ctx:
                self.load(sweep)
            self.assertIn(msg, str(ctx.exception))


# ------------------------------------------------------------------ folder + naming


class TestFolderSource(SweepCase):
    def test_filters_by_mtime_type_and_link(self) -> None:
        pdf(self.inbox / "physio-1.pdf", "new")
        pdf(self.inbox / "clinic-old.pdf", "old", when=OLD)
        (self.inbox / "notes.txt").write_text("x", encoding="utf-8")
        (self.inbox / "fake.pdf").write_bytes(b"not a pdf")
        (self.inbox / "link.pdf").symlink_to(self.inbox / "physio-1.pdf")
        img = self.inbox / "scan.JPG"
        img.write_bytes(b"\xff\xd8\xff")
        os.utime(img, (RECENT, RECENT))
        found = {c.name: c for c in self.folder()}
        self.assertEqual(set(found), {"physio-1.pdf", "scan.JPG"})
        self.assertEqual(found["physio-1.pdf"].provider, "APR")
        self.assertIsNone(found["scan.JPG"].provider)
        self.assertEqual(found["physio-1.pdf"].source, FOLDER)

    def test_missing_folder_is_usage_error(self) -> None:
        with self.assertRaises(UsageError):
            list(folder_candidates(self.inbox / "nope", SINCE, None))

    def test_unreadable_file_is_skipped_with_a_warning(self) -> None:
        pdf(self.inbox / "physio-1.pdf", "fine")
        pdf(self.inbox / "locked.pdf", "secret body")
        real_head = sweep_sources._head

        def head(path: Path) -> bytes:
            if path.name == "locked.pdf":
                raise PermissionError(13, "denied")
            return real_head(path)

        warnings: list[str] = []
        with patch("claims.sweep_sources._head", head):
            found = list(folder_candidates(self.inbox, SINCE, self.cfg.sweep, warnings))
        self.assertEqual([c.name for c in found], ["physio-1.pdf"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("locked.pdf", warnings[0])
        self.assertNotIn("secret", warnings[0])

    def test_cli_reports_unreadable_file_warning(self) -> None:
        pdf(self.inbox / "physio-1.pdf", "fine")
        pdf(self.inbox / "locked.pdf", "locked")
        real_head = sweep_sources._head

        def head(path: Path) -> bytes:
            if path.name == "locked.pdf":
                raise PermissionError(13, "denied")
            return real_head(path)

        with patch("claims.sweep_sources._head", head):
            rc, out, err = self.sweep_cli()
        self.assertEqual(rc, 0)
        self.assertIn("warning: folder: skipped locked.pdf", err)
        self.assertIn("new 1", out)


class TestNaming(SweepCase):
    def test_letters_extend_past_z(self) -> None:
        taken: set[str] = set()
        names = [intake_name("APR", date(2026, 12, 16), ".pdf", taken) for _ in range(28)]
        self.assertEqual(names[0], "APR-2026-12-16-a.pdf")
        self.assertEqual(names[25], "APR-2026-12-16-z.pdf")
        self.assertEqual(names[26], "APR-2026-12-16-aa.pdf")
        self.assertEqual(len(set(names)), 28)

    def test_same_provider_and_date_get_successive_suffixes(self) -> None:
        pdf(self.inbox / "physio-1.pdf", "one")
        pdf(self.inbox / "physio-2.pdf", "two")
        pdf(self.inbox / "clinic-1.pdf", "three")
        pdf(self.inbox / "other.pdf", "four")
        result, _ = self.plan()
        self.assertEqual(
            sorted(i.file for i in result.new),
            [
                "APR-2026-12-16-a.pdf",
                "APR-2026-12-16-b.pdf",
                "EXC-2026-12-16-a.pdf",
                "UNK-2026-12-16-a.pdf",
            ],
        )

    def test_existing_intake_name_is_skipped(self) -> None:
        pdf(self.intake / "APR-2026-12-16-a.pdf", "already reviewed")
        pdf(self.inbox / "physio-1.pdf", "new one")
        result, _ = self.plan()
        self.assertEqual([i.file for i in result.new], ["APR-2026-12-16-b.pdf"])

    def test_name_recorded_in_sweep_yaml_stays_reserved(self) -> None:
        # The reviewer deleted the rejected file; its name must not be reused.
        self.round_dir.mkdir(parents=True, exist_ok=True)
        entry = {"file": "intake/APR-2026-12-16-a.pdf", "sha256": "0" * 64}
        (self.round_dir / SWEEP_FILE).write_text(
            yaml.safe_dump({"round": 3, "candidates": [entry]}), encoding="utf-8"
        )
        pdf(self.inbox / "physio-1.pdf", "new one")
        result, _ = self.plan()
        self.assertEqual([i.file for i in result.new], ["APR-2026-12-16-b.pdf"])


# ------------------------------------------------------------------ dedupe


class TestDedupe(SweepCase):
    def test_against_archived_intake_round_yaml_swept_and_batch(self) -> None:
        pdf(self.env.round_dir(1) / "Receipts" / "Clinic" / "Pat" / "r.pdf", "archived")
        pdf(self.env.round_dir(2) / "intake" / "x.pdf", "in intake")
        outside = pdf(self.env.root / "elsewhere" / "named.pdf", "named by round.yaml")
        self.env.receipt("Receipts/pat-1.pdf")
        self.env.write_round([receipt_entry(), receipt_entry(invoice="2", file=str(outside))])
        (self.round_dir).mkdir(parents=True, exist_ok=True)
        (self.round_dir / SWEEP_FILE).write_text(
            yaml.safe_dump({"round": 3, "candidates": [{"sha256": self._sha("rejected")}]}),
            encoding="utf-8",
        )
        for tag in ("archived", "in intake", "named by round.yaml", "rejected", "fresh"):
            pdf(self.inbox / f"{tag.replace(' ', '_')}.pdf", tag)
        pdf(self.inbox / "fresh_copy.pdf", "fresh")
        result, planned = self.plan()
        self.assertEqual(len(planned), 1)
        self.assertEqual(result.found, {FOLDER: 6})
        self.assertEqual(result.duplicates, {FOLDER: 5})
        self.assertEqual(result.duplicate_of, {ARCHIVED: 2, INTAKE: 1, SWEPT: 1, BATCH: 1})

    def test_missing_round_yaml_file_warns(self) -> None:
        self.env.receipt("Receipts/pat-1.pdf")
        self.env.write_round([receipt_entry()])
        (self.env.round_dir(1) / "Receipts" / "pat-1.pdf").unlink()
        result, _ = self.plan([])
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("receipts[0].file not found", result.warnings[0])

    def test_unconfigured_round(self) -> None:
        with self.assertRaises(ConfigError):
            plan_sweep(self.cfg, 9, SINCE, [])

    def test_unreadable_sweep_yaml_is_refused(self) -> None:
        self.round_dir.mkdir(parents=True)
        (self.round_dir / SWEEP_FILE).write_text("candidates: nope\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self.plan([])

    @staticmethod
    def _sha(tag: str) -> str:
        import hashlib

        return hashlib.sha256(b"%PDF-1.4\n% " + tag.encode() + b"\n").hexdigest()


# ------------------------------------------------------------------ dry run + apply


class TestDryRun(SweepCase):
    def test_writes_nothing(self) -> None:
        pdf(self.inbox / "physio-1.pdf", "one")
        pdf(self.inbox / "other.pdf", "two")
        before = snapshot(self.env.root)
        rc, out, _ = self.sweep_cli()
        self.assertEqual(rc, 0)
        self.assertEqual(snapshot(self.env.root), before)
        self.assertIn("would sweep round 3", out)
        self.assertIn("+ APR-2026-12-16-a.pdf (folder)", out)
        self.assertIn("pass --apply", out)


class TestApply(SweepCase):
    def setUp(self) -> None:
        super().setUp()
        self.a = pdf(self.inbox / "physio-1.pdf", "one")
        self.b = pdf(self.inbox / "physio-2.pdf", "two")
        self.text = patch(
            "claims.statements.pdf_to_text",
            return_value="Invoice #A-1042\nDate: December 15, 2026\nTotal paid $85.00\n",
        )
        self.text.start()
        self.addCleanup(self.text.stop)

    def test_copies_and_records(self) -> None:
        rc, out, _ = self.sweep_cli("--apply")
        self.assertEqual(rc, 0, out)
        self.assertIn("swept round 3", out)
        names = sorted(p.name for p in self.intake.iterdir())
        self.assertEqual(names, ["APR-2026-12-16-a.pdf", "APR-2026-12-16-b.pdf"])
        self.assertEqual((self.intake / names[0]).read_bytes(), self.a.read_bytes())
        self.assertEqual((self.intake / names[1]).read_bytes(), self.b.read_bytes())
        for n in names:
            self.assertEqual(stat.S_IMODE((self.intake / n).stat().st_mode), 0o600)
        sweep_path = self.round_dir / SWEEP_FILE
        self.assertEqual(stat.S_IMODE(sweep_path.stat().st_mode), 0o600)
        doc = yaml.safe_load(sweep_path.read_text(encoding="utf-8"))
        first = doc["candidates"][0]
        self.assertEqual(first["file"], "intake/APR-2026-12-16-a.pdf")
        self.assertEqual(first["source"], FOLDER)
        self.assertEqual(first["origin"], str(self.inbox))
        self.assertEqual(first["original_name"], "physio-1.pdf")
        self.assertEqual(first["sha256"], file_sha256(self.a))
        self.assertEqual(first["provider_guess"], "APR")
        self.assertEqual(first["received"], "2026-12-16T09:30")
        self.assertEqual(
            first["guess"], {"invoice": "A-1042", "date": "2026-12-15", "amount": "85.00"}
        )
        self.assertFalse((self.round_dir / "round.yaml").exists())
        self.assertFalse(any(p.name.startswith(".sweep-") for p in self.intake.iterdir()))

    def test_rerun_is_idempotent(self) -> None:
        self.sweep_cli("--apply")
        before = snapshot(self.env.root)
        rc, out, _ = self.sweep_cli("--apply", "--format", "json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["new"], [])
        self.assertEqual(data["duplicate_of"], {INTAKE: 2})
        self.assertEqual(snapshot(self.env.root), before)

    def test_appends_to_existing_sweep_yaml(self) -> None:
        self.sweep_cli("--apply")
        pdf(self.inbox / "physio-3.pdf", "three")
        self.sweep_cli("--apply")
        doc = yaml.safe_load((self.round_dir / SWEEP_FILE).read_text(encoding="utf-8"))
        self.assertEqual(
            [e["file"] for e in doc["candidates"]],
            [
                "intake/APR-2026-12-16-a.pdf",
                "intake/APR-2026-12-16-b.pdf",
                "intake/APR-2026-12-16-c.pdf",
            ],
        )

    def test_round_yaml_is_never_written(self) -> None:
        self.env.receipt("Receipts/pat-1.pdf", rnd=3)
        rf = self.env.write_round([receipt_entry()], rnd=3)
        before = rf.read_bytes()
        self.sweep_cli("--apply")
        self.assertEqual(rf.read_bytes(), before)

    def test_refuses_conflicting_existing_file_before_copying(self) -> None:
        result, planned = self.plan()
        conflict = pdf(self.intake / "APR-2026-12-16-b.pdf", "someone else's")
        with self.assertRaises(ConfigError) as ctx:
            apply_sweep(self.cfg, result, planned)
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual(sorted(p.name for p in self.intake.iterdir()), [conflict.name])
        self.assertEqual(conflict.read_bytes(), b"%PDF-1.4\n% someone else's\n")
        self.assertFalse((self.round_dir / SWEEP_FILE).exists())

    def test_link_never_replaces_a_file_that_appears_late(self) -> None:
        result, planned = self.plan()
        conflict = pdf(self.intake / "APR-2026-12-16-b.pdf", "raced in")
        with (
            patch.object(sweep_mod, "_check_destinations"),
            self.assertRaises(ConfigError) as ctx,
        ):
            apply_sweep(self.cfg, result, planned)
        self.assertIn("not replaced", str(ctx.exception))
        self.assertEqual(conflict.read_bytes(), b"%PDF-1.4\n% raced in\n")
        # The copy that did land is recorded; the refused one is not.
        doc = yaml.safe_load((self.round_dir / SWEEP_FILE).read_text(encoding="utf-8"))
        self.assertEqual([e["file"] for e in doc["candidates"]], ["intake/APR-2026-12-16-a.pdf"])

    def test_source_changed_after_plan_is_refused(self) -> None:
        result, planned = self.plan()
        self.a.write_bytes(b"%PDF-1.4\n% edited\n")
        with self.assertRaises(ConfigError) as ctx:
            apply_sweep(self.cfg, result, planned)
        self.assertIn("source changed", str(ctx.exception))

    def test_sweep_yaml_write_failure_keeps_the_copy_error(self) -> None:
        result, planned = self.plan()
        real_copy = sweep_mod._copy_one
        calls: list[str] = []

        def copy(intake: Path, p: Any) -> None:
            calls.append(p.item.file)
            if len(calls) == 2:
                raise ConfigError("second copy failed")
            real_copy(intake, p)

        with (
            patch("claims.sweep._copy_one", copy),
            patch("claims.sweep.atomic_write_text", side_effect=OSError("disk full")),
            self.assertRaises(OSError) as ctx,
        ):
            apply_sweep(self.cfg, result, planned)
        self.assertEqual(str(ctx.exception), "disk full")
        self.assertIsInstance(ctx.exception.__context__, ConfigError)
        self.assertIn("second copy failed", str(ctx.exception.__context__))

    def test_interrupt_mid_copy_still_records_what_landed(self) -> None:
        result, planned = self.plan()
        real_copy = sweep_mod._copy_one
        calls: list[str] = []

        def copy(intake: Path, p: Any) -> None:
            calls.append(p.item.file)
            if len(calls) == 2:
                raise KeyboardInterrupt
            real_copy(intake, p)

        with patch("claims.sweep._copy_one", copy), self.assertRaises(KeyboardInterrupt):
            apply_sweep(self.cfg, result, planned)
        doc = yaml.safe_load((self.round_dir / SWEEP_FILE).read_text(encoding="utf-8"))
        self.assertEqual([e["file"] for e in doc["candidates"]], [f"intake/{calls[0]}"])

    def test_copy_error_still_raised_after_sweep_yaml_is_written(self) -> None:
        result, planned = self.plan()
        self.b.write_bytes(b"%PDF-1.4\n% edited\n")
        with self.assertRaises(ConfigError):
            apply_sweep(self.cfg, result, planned)
        self.assertEqual(len(list(self.intake.glob("APR-*"))), 1)
        self.assertTrue((self.round_dir / SWEEP_FILE).is_file())

    def test_symlinked_sweep_yaml_is_refused(self) -> None:
        self.round_dir.mkdir(parents=True)
        target = self.env.root / "target.yaml"
        target.write_text("round: 3\ncandidates: []\n", encoding="utf-8")
        (self.round_dir / SWEEP_FILE).symlink_to(target)
        result, planned = self.plan()
        with self.assertRaises(ConfigError):
            apply_sweep(self.cfg, result, planned)
        self.assertFalse(self.intake.exists())


class TestGuesses(unittest.TestCase):
    def test_parses_fields(self) -> None:
        g = guess_from_text("Receipt No. 0042\n2026-12-03\nAmount: $1,085.50")
        self.assertEqual((g.invoice, g.date, g.amount), ("0042", "2026-12-03", "1085.50"))

    def test_nothing_found(self) -> None:
        self.assertEqual(guess_from_text("Receipt for services").as_dict(), {})

    def test_invoice_skips_words_without_digits(self) -> None:
        g = guess_from_text("Receipt for services\nInvoice number: INV-77")
        self.assertEqual(g.invoice, "INV-77")

    def test_no_pdftotext_means_no_guess(self) -> None:
        with patch("claims.statements.shutil.which", return_value=None):
            self.assertIsNone(sweep_mod.guess_from_pdf(Path("x.pdf")))


# ------------------------------------------------------------------ whatsapp


def make_whatsapp(root: Path, rows: list[tuple[str, float, str, str]]) -> Path:
    """A minimal ChatStorage.sqlite + Message/ media tree; rows are (chat, unix, rel, title)."""
    db = root / "wa" / "ChatStorage.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER,
                                 ZMESSAGEDATE REAL);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER,
                                   ZMEDIALOCALPATH TEXT, ZTITLE TEXT);
        """
    )
    chats: dict[str, int] = {}
    for i, (chat, unix, rel, title) in enumerate(rows, start=1):
        pk = chats.setdefault(chat, len(chats) + 1)
        conn.execute("INSERT OR IGNORE INTO ZWACHATSESSION VALUES (?, ?)", (pk, chat))
        conn.execute("INSERT INTO ZWAMESSAGE VALUES (?, ?, ?)", (i, pk, unix - APPLE_EPOCH_OFFSET))
        conn.execute("INSERT INTO ZWAMEDIAITEM VALUES (?, ?, ?, ?)", (i, i, rel, title))
    conn.commit()
    conn.close()
    return db


class TestWhatsApp(SweepCase):
    def test_media_from_configured_chats_since(self) -> None:
        media = self.env.root / "wa" / "Message" / "Media"
        pdf(media / "a" / "uuid1.pdf", "wa one")
        pdf(media / "a" / "uuid2.pdf", "wa old")
        pdf(media / "b" / "uuid3.pdf", "other chat")
        pdf(self.env.root / "wa" / "escape.pdf", "outside media")
        make_whatsapp(
            self.env.root,
            [
                ("Example Physio Desk", RECENT, "Media/a/uuid1.pdf", "Receipt Dec.pdf"),
                ("Example Physio Desk", OLD, "Media/a/uuid2.pdf", ""),
                ("Someone Else", RECENT, "Media/b/uuid3.pdf", ""),
                ("example physio desk", RECENT, "../escape.pdf", ""),
                ("Example Physio Desk", RECENT, "Media/a/missing.pdf", ""),
            ],
        )
        found = list(whatsapp_candidates(require_sweep(self, self.cfg.sweep), SINCE))
        self.assertEqual([c.name for c in found], ["Receipt Dec.pdf"])
        self.assertEqual(found[0].provider, "APR")
        self.assertEqual(found[0].source, WHATSAPP)
        self.assertEqual(found[0].received, datetime(2026, 12, 16, 9, 30))

    def test_caption_is_not_taken_as_a_file_name(self) -> None:
        media = self.env.root / "wa" / "Message" / "Media"
        for rel in ("a/1.jpg", "a/2.jpg", "a/3.jpg", "a/4.jpg"):
            (media / rel).parent.mkdir(parents=True, exist_ok=True)
            (media / rel).write_bytes(b"\xff\xd8\xff" + rel.encode())
        chat = "Example Physio Desk"
        make_whatsapp(
            self.env.root,
            [
                (chat, RECENT, "Media/a/1.jpg", "Paid 42.50"),
                (chat, RECENT, "Media/a/2.jpg", "Thanks Dr. Smith"),
                (chat, RECENT, "Media/a/3.jpg", "Dec receipt.JPG"),
                (chat, RECENT, "Media/a/4.jpg", "scan.pdf"),
            ],
        )
        found = list(whatsapp_candidates(require_sweep(self, self.cfg.sweep), SINCE))
        self.assertEqual(
            sorted(c.name for c in found), ["1.jpg", "2.jpg", "4.jpg", "Dec receipt.JPG"]
        )

    def test_unreadable_media_is_skipped_with_a_warning(self) -> None:
        media = self.env.root / "wa" / "Message" / "Media"
        pdf(media / "a" / "ok.pdf", "ok")
        pdf(media / "a" / "locked.pdf", "locked")
        chat = "Example Physio Desk"
        make_whatsapp(
            self.env.root,
            [(chat, RECENT, "Media/a/ok.pdf", ""), (chat, RECENT, "Media/a/locked.pdf", "")],
        )
        real_head = sweep_sources._head

        def head(path: Path) -> bytes:
            if path.name == "locked.pdf":
                raise PermissionError(13, "denied")
            return real_head(path)

        warnings: list[str] = []
        with patch("claims.sweep_sources._head", head):
            found = list(whatsapp_candidates(require_sweep(self, self.cfg.sweep), SINCE, warnings))
        self.assertEqual([c.name for c in found], ["ok.pdf"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("locked.pdf", warnings[0])

    def test_search_media_no_chats(self) -> None:
        self.assertEqual(search_media([], 0.0, db_path="/nonexistent"), [])

    def test_cli_whatsapp(self) -> None:
        pdf(self.env.root / "wa" / "Message" / "Media" / "u.pdf", "wa")
        make_whatsapp(self.env.root, [("Example Physio Desk", RECENT, "Media/u.pdf", "")])
        rc, out, _ = run(
            "round", "sweep", "3", "--since", "2026-12-01", "--whatsapp",
            "--config", str(self.env.config_path), "--format", "json",
        )  # fmt: skip
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["found"], {WHATSAPP: 1})
        self.assertEqual(data["new"][0]["file"], "APR-2026-12-16-a.pdf")


# ------------------------------------------------------------------ gmail


def gmail_message(mid: str, unix: float, parts: list[tuple[str, str, bytes]]) -> dict[str, Any]:
    return {
        "id": mid,
        "internalDate": str(int(unix * 1000)),
        "payload": {
            "parts": [
                {"filename": name, "mimeType": "application/pdf", "body": {"attachmentId": aid}}
                for name, aid, _ in parts
            ]
        },
        "_attachments": {aid: data for _, aid, data in parts},
    }


class TestGmail(SweepCase):
    def client(self) -> FakeGmailClient:
        return FakeGmailClient(
            messages={
                "m1": gmail_message(
                    "m1",
                    RECENT,
                    [
                        ("../inv 1.pdf", "a1", b"%PDF-1.4 gmail one"),
                        ("logo.gif", "a2", b"GIF89a"),
                        ("fake.pdf", "a3", b"nope"),
                    ],
                ),
                "m2": gmail_message("m2", OLD, [("old.pdf", "b1", b"%PDF-1.4 old")]),
                "m3": gmail_message("m3", RECENT, [("r.pdf", "c1", b"%PDF-1.4 clinic")]),
            },
            message_ids_by_query={
                "from:(billing@physio.example.test)": ["m1", "m2"],
                "(subject:receipt)": ["m3", "m1"],
            },
        )

    def test_queries(self) -> None:
        tail = f"has:attachment after:{int(SINCE.timestamp())}"
        self.assertEqual(
            gmail_queries(require_sweep(self, self.cfg.sweep), SINCE),
            [
                ("APR", f"from:(billing@physio.example.test) {tail}"),
                ("EXC", f"(subject:receipt) {tail}"),
            ],
        )

    def test_attachments_since(self) -> None:
        fake = self.client()
        found = list(
            gmail_candidates(require_sweep(self, self.cfg.sweep), SINCE, "p", lambda _p: fake)
        )
        self.assertEqual(
            [(c.name, c.provider) for c in found], [("inv 1.pdf", "APR"), ("r.pdf", "EXC")]
        )
        self.assertTrue(all(c.source == GMAIL for c in found))

    def test_cli_gmail_apply(self) -> None:
        fake = self.client()
        with patch("claims.sweep_sources.gmail_client", return_value=fake) as factory:
            rc, out, _ = run(
                "round", "sweep", "3", "--since", "2026-12-01", "--gmail-profile", "p",
                "--config", str(self.env.config_path), "--apply",
            )  # fmt: skip
        self.assertEqual(rc, 0, out)
        factory.assert_called_once_with("p")
        self.assertEqual((self.intake / "APR-2026-12-16-a.pdf").read_bytes(), b"%PDF-1.4 gmail one")
        self.assertTrue((self.intake / "EXC-2026-12-16-a.pdf").is_file())


# ------------------------------------------------------------------ cli errors


class TestCliErrors(SweepCase):
    def test_no_source(self) -> None:
        rc, _, err = run(
            "round", "sweep", "3", "--since", "2026-12-01", "--config", str(self.env.config_path)
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("no source", err)

    def test_bad_since(self) -> None:
        for value in ("2026-12", "2026-02-30", "2026-12-01 10:00"):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                run("round", "sweep", "3", "--since", value, "--folder", str(self.inbox))

    def test_whatsapp_needs_sweep_section(self) -> None:
        env = BuildEnv()
        self.addCleanup(env.cleanup)
        rc, _, err = run(
            "round", "sweep", "3", "--since", "2026-12-01", "--whatsapp",
            "--config", str(env.config_path),
        )  # fmt: skip
        self.assertNotEqual(rc, 0)
        self.assertIn("sweep: section", err)

    def test_unconfigured_round(self) -> None:
        rc, _, err = run(
            "round", "sweep", "9", "--since", "2026-12-01", "--folder", str(self.inbox),
            "--config", str(self.env.config_path),
        )  # fmt: skip
        self.assertNotEqual(rc, 0)
        self.assertIn("round 9 is not configured", err)


if __name__ == "__main__":
    unittest.main()
