"""forms.sidecar: atomic owner-only write, symlink refusal, strict read."""

from __future__ import annotations

import json
import os
import stat
import unittest
from pathlib import Path

from core.fileutil import SymlinkDestinationError
from forms.attachments import AttachmentRecord
from forms.sidecar import SIDECAR_VERSION, Sidecar, read_sidecar, write_sidecar
from tests.forms_tests.fixtures_case import FormsCase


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


def good_data() -> dict:
    return {
        "version": SIDECAR_VERSION,
        "form": "demo-form",
        "template_sha256": "a" * 64,
        "template_pages": 2,
        "pdf_sha256": "b" * 64,
        "flattened": False,
        "fields_written": ["first"],
        "attachments": [{"index": 1, "sha256": "c" * 64, "pages": 1, "page_sha256": ["d" * 64]}],
    }


class TestReadSidecar(FormsCase):
    def read(self, data: object | None = None, *, text: str | None = None) -> Sidecar:
        path = Path(self.tmpdir) / "x.pdf.forms.json"
        path.write_text(text if text is not None else json.dumps(data), encoding="utf-8")
        return read_sidecar(str(path))

    def assertRejected(self, data: object, fragment: str) -> None:
        with self.assertRaises(ValueError) as caught:
            self.read(data)
        self.assertIn(fragment, str(caught.exception))

    def test_round_trip_preserves_every_field(self):
        original = make_sidecar()
        path = str(Path(self.tmpdir) / "rt.pdf.forms.json")
        write_sidecar(path, original)
        self.assertEqual(read_sidecar(path), original)

    def test_a_well_formed_record_reads_back(self):
        sc = self.read(good_data())
        self.assertEqual(sc.fields_written, ("first",))
        self.assertEqual(sc.attachments, (AttachmentRecord(1, "c" * 64, 1, ("d" * 64,)),))
        self.assertIs(sc.flattened, False)

    def test_missing_file_is_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            read_sidecar(str(Path(self.tmpdir) / "absent.forms.json"))

    def test_invalid_json_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.read(text="{not json")
        self.assertEqual(str(caught.exception), "sidecar is not valid JSON")

    def test_a_non_object_sidecar_is_rejected(self):
        for payload in ([], "text", 3, None):
            with self.subTest(payload=payload):
                self.assertRejected(payload, "sidecar is not an object")

    def test_wrong_typed_integer_fields_are_rejected(self):
        for key in ("version", "template_pages"):
            for bad in ("2", 2.5, True, None):
                with self.subTest(key=key, bad=bad):
                    data = good_data()
                    data[key] = bad
                    self.assertRejected(data, f"{key!r} is not an integer")

    def test_wrong_typed_string_fields_are_rejected(self):
        for key in ("form", "template_sha256", "pdf_sha256"):
            for bad in (1, None, ["x"]):
                with self.subTest(key=key, bad=bad):
                    data = good_data()
                    data[key] = bad
                    self.assertRejected(data, f"{key!r} is not a string")

    def test_wrong_typed_list_field_is_rejected(self):
        for bad in ("first", ["first", 2], None, {"first": 1}):
            with self.subTest(bad=bad):
                data = good_data()
                data["fields_written"] = bad
                self.assertRejected(data, "'fields_written' is not a list of strings")

    def test_mistyped_flattened_or_attachments_are_rejected(self):
        for key, bad in (
            ("flattened", "yes"),
            ("flattened", 1),
            ("attachments", {}),
            ("attachments", None),
        ):
            with self.subTest(key=key, bad=bad):
                data = good_data()
                data[key] = bad
                self.assertRejected(data, "sidecar flattened/attachments mistyped")

    def test_a_non_object_attachment_record_is_rejected(self):
        data = good_data()
        data["attachments"] = ["not-a-record"]
        self.assertRejected(data, "sidecar attachment record is not an object")

    def test_a_malformed_attachment_record_names_the_bad_key(self):
        cases = {
            "index": ("1", "'index' is not an integer"),
            "sha256": (7, "'sha256' is not a string"),
            "pages": (None, "'pages' is not an integer"),
            "page_sha256": ([1], "'page_sha256' is not a list of strings"),
        }
        for key, (bad, fragment) in cases.items():
            with self.subTest(key=key):
                data = good_data()
                data["attachments"][0][key] = bad
                self.assertRejected(data, fragment)


if __name__ == "__main__":
    unittest.main()
