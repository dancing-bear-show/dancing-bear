"""forms.sidecar: atomic owner-only write, symlink refusal, strict read."""

from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path

from core.fileutil import SymlinkDestinationError
from forms.attachments import AttachmentRecord
from forms.sidecar import SIDECAR_VERSION, Sidecar, read_sidecar, write_sidecar
from tests.forms_tests.fixtures import FormsCase


def make_sidecar() -> Sidecar:
    return Sidecar(
        version=SIDECAR_VERSION,
        form="demo-form",
        template_sha256="a" * 64,
        template_pages=2,
        pdf_sha256="b" * 64,
        flattened=True,
        fields_written=("first", "second"),
        attachments=(AttachmentRecord(1, "c" * 64, 2, ("d" * 64, "e" * 64)),),
    )


class TestWriteSidecar(FormsCase):
    def test_refuses_to_write_through_a_symlink(self):
        victim = Path(self.tmpdir) / "victim.txt"
        victim.write_text("keep me", encoding="utf-8")
        link = Path(self.tmpdir) / "out.pdf.forms.json"
        os.symlink(victim, link)
        with self.assertRaises(SymlinkDestinationError):
            write_sidecar(str(link), make_sidecar())
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep me")
        self.assertTrue(link.is_symlink())

    def test_existing_wider_file_is_narrowed_to_owner_only(self):
        path = Path(self.tmpdir) / "x.forms.json"
        path.write_text("{}", encoding="utf-8")
        path.chmod(0o644)
        write_sidecar(str(path), make_sidecar())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
