"""claims.store: statement import, content-hash dedupe, dry run."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from claims.store import NOT_A_PDF, SYMLINK, SkippedFile, import_statements


class TestImport(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / "dl"
        self.dest = Path(tmp.name) / "stmts"
        self.src.mkdir()

    def pdf(self, name: str, body: bytes) -> None:
        (self.src / name).write_bytes(b"%PDF-1.4\n" + body)

    def test_imports_new_and_dedupes_by_content(self) -> None:
        self.pdf("Claim Statement.pdf", b"a")
        self.pdf("Claim Statement (1).pdf", b"a")  # same bytes, other name
        self.pdf("Claim Statement 2.pdf", b"b")
        self.pdf("Unrelated.pdf", b"c")
        r = import_statements(self.src, self.dest)
        self.assertEqual(len(r.imported), 2)
        self.assertEqual(len(r.duplicate), 1)
        self.assertFalse((self.dest / "Unrelated.pdf").exists())
        again = import_statements(self.src, self.dest)
        self.assertEqual((len(again.imported), len(again.duplicate)), (0, 3))

    def test_name_collision_gets_suffix(self) -> None:
        self.dest.mkdir()
        (self.dest / "Claim Statement.pdf").write_bytes(b"%PDF-1.4\nold")
        self.pdf("Claim Statement.pdf", b"new")
        r = import_statements(self.src, self.dest)
        self.assertEqual(r.imported, ["Claim Statement (2).pdf"])
        self.assertEqual((self.dest / "Claim Statement.pdf").read_bytes(), b"%PDF-1.4\nold")

    def test_non_pdf_is_skipped(self) -> None:
        (self.src / "Claim Statement.pdf").write_text("<html>login</html>")
        r = import_statements(self.src, self.dest)
        self.assertEqual(r.imported, [])
        self.assertEqual(r.skipped, [SkippedFile("Claim Statement.pdf", NOT_A_PDF)])

    def test_directory_with_a_pdf_name_is_skipped(self) -> None:
        (self.src / "Claim Statement 5.pdf").mkdir()
        r = import_statements(self.src, self.dest)
        self.assertEqual(r.skipped, [SkippedFile("Claim Statement 5.pdf", NOT_A_PDF)])

    def test_uppercase_suffix_is_imported(self) -> None:
        self.pdf("Claim Statement 3.PDF", b"a")
        r = import_statements(self.src, self.dest)
        self.assertEqual(r.imported, ["Claim Statement 3.PDF"])
        self.assertTrue((self.dest / "Claim Statement 3.PDF").is_file())

    def test_uppercase_suffix_in_dest_counts_as_already_imported(self) -> None:
        self.dest.mkdir()
        (self.dest / "Claim Statement 3.PDF").write_bytes(b"%PDF-1.4\na")
        self.pdf("Claim Statement 3 (1).pdf", b"a")
        r = import_statements(self.src, self.dest)
        self.assertEqual((r.imported, r.duplicate), ([], ["Claim Statement 3 (1).pdf"]))

    def test_symlink_is_skipped_and_reported_as_a_symlink(self) -> None:
        real = self.src.parent / "elsewhere.pdf"
        real.write_bytes(b"%PDF-1.4\nreal")
        (self.src / "Claim Statement 4.pdf").symlink_to(real)
        r = import_statements(self.src, self.dest)
        self.assertEqual(r.imported, [])
        self.assertEqual(r.skipped, [SkippedFile("Claim Statement 4.pdf", SYMLINK)])
        self.assertFalse(self.dest.exists())

    def test_dry_run_copies_nothing(self) -> None:
        self.pdf("Claim Statement.pdf", b"a")
        r = import_statements(self.src, self.dest, dry_run=True)
        self.assertEqual(r.imported, ["Claim Statement.pdf"])
        self.assertTrue(r.dry_run)
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
