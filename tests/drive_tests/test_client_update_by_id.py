"""DriveClient.upload(update_file_id=...): MIME-checked in-place update by file id."""

from __future__ import annotations

from pathlib import Path

from core.cli_errors import ExitCode
from drive.client import CONVERT_TARGETS, DriveError, guess_mime
from tests.drive_tests.test_client import DriveClientTestCase
from tests.fakes.drive import drive_file

SHEET_MIME = CONVERT_TARGETS["sheets"]
SLIDES_MIME = CONVERT_TARGETS["slides"]
PDF_MIME = "application/pdf"


def _google_http_error(message: str) -> Exception:
    """An exception whose class lives in googleapiclient, as a real 404 would."""
    err_cls = type("HttpError", (Exception,), {"__module__": "googleapiclient.errors"})
    return err_cls(message)


class TestUpdateById(DriveClientTestCase):
    def test_matching_target_calls_get_then_update_only(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.get"] = [drive_file("ID1", "a.pdf")]
        self.service.responses["files.update"] = [drive_file("ID1", "a.pdf")]

        result = self.client.upload(path, update_file_id="ID1")

        self.assertEqual([name for name, _ in self.service.calls], ["files.get", "files.update"])
        self.assertEqual(self.only_call("files.get")["fileId"], "ID1")
        update = self.only_call("files.update")
        self.assertEqual(update["fileId"], "ID1")
        self.assertEqual(update["media_body"], ("media", path, PDF_MIME))
        self.assertNotIn("body", update)
        self.assertEqual((result.action, result.file.id), ("updated", "ID1"))

    def test_convert_slides_accepts_google_presentation_target(self) -> None:
        path = self.make_file("deck.pptx")
        self.service.responses["files.get"] = [drive_file("P1", "deck", mimeType=SLIDES_MIME)]
        self.service.responses["files.update"] = [drive_file("P1", "deck", mimeType=SLIDES_MIME)]

        result = self.client.upload(path, convert="slides", update_file_id="P1")

        self.assertEqual([name for name, _ in self.service.calls], ["files.get", "files.update"])
        self.assertEqual(self.only_call("files.update")["fileId"], "P1")
        self.assertEqual(result.action, "updated")

    def test_convert_slides_accepts_raw_office_target(self) -> None:
        path = self.make_file("deck.pptx")
        raw = guess_mime(Path(path))
        self.service.responses["files.get"] = [drive_file("P2", "deck.pptx", mimeType=raw)]
        self.service.responses["files.update"] = [drive_file("P2", "deck.pptx", mimeType=raw)]

        self.client.upload(path, convert="slides", update_file_id="P2")

        self.assertEqual(self.only_call("files.update")["fileId"], "P2")

    def test_mismatched_target_raises_usage_and_never_updates(self) -> None:
        path = self.make_file("deck.pptx")
        self.service.responses["files.get"] = [drive_file("S1", "sheet", mimeType=SHEET_MIME)]

        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, convert="slides", update_file_id="S1")

        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual([name for name, _ in self.service.calls], ["files.get"])
        self.assertEqual(self.service.calls_to("files.update"), [])

    def test_pdf_target_for_raw_upload_of_other_type_is_rejected(self) -> None:
        path = self.make_file("pic.png")
        self.service.responses["files.get"] = [drive_file("D1", "x.pdf", mimeType=PDF_MIME)]

        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, update_file_id="D1")

        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(self.service.calls_to("files.update"), [])

    def test_empty_update_id_raises_usage_and_makes_no_api_call(self) -> None:
        path = self.make_file("a.pdf")

        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, update_file_id="")

        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(self.service.calls, [])

    def test_missing_mime_type_fails_closed_as_unknown_type(self) -> None:
        path = self.make_file("a.pdf")
        for current in ({"id": "ID1", "name": "a.pdf"}, {"id": "ID1", "mimeType": None}):
            self.service.responses["files.get"] = [current]
            with self.subTest(current=current), self.assertRaises(DriveError) as ctx:
                self.client.upload(path, update_file_id="ID1")
            self.assertEqual(ctx.exception.code, ExitCode.USAGE)
            self.assertIn("unknown type", str(ctx.exception))
            self.assertEqual(self.service.calls_to("files.update"), [])

    def test_not_found_id_raises_drive_error_and_never_updates(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.get"] = [_google_http_error("404 File not found")]

        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, update_file_id="NOPE")

        self.assertIn("NOPE", str(ctx.exception))
        self.assertEqual(self.service.calls_to("files.update"), [])
        self.assertEqual(self.service.calls_to("files.create"), [])

    def test_update_with_overwrite_is_usage_error_without_calls(self) -> None:
        path = self.make_file("a.pdf")

        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, overwrite=True, update_file_id="ID1")

        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(self.service.calls, [])

    def test_update_with_folder_is_usage_error_without_calls(self) -> None:
        path = self.make_file("a.pdf")

        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, folder_id="FOLD", update_file_id="ID1")

        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(self.service.calls, [])

    def test_invalid_convert_is_usage_error_before_any_call(self) -> None:
        path = self.make_file("a.pdf")

        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, convert="nope", update_file_id="ID1")

        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(self.service.calls, [])

    def test_missing_local_file_is_not_found_before_any_call(self) -> None:
        with self.assertRaises(DriveError) as ctx:
            self.client.upload(str(self.dir / "absent.pdf"), update_file_id="ID1")

        self.assertEqual(ctx.exception.code, ExitCode.NOT_FOUND)
        self.assertEqual(self.service.calls, [])


class TestPositionalCallShapeUnchanged(DriveClientTestCase):
    def test_plain_upload_creates_without_get(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.create"] = [drive_file("N1", "a.pdf")]

        result = self.client.upload(path, "FOLD", None, False)

        self.assertEqual([name for name, _ in self.service.calls], ["files.create"])
        self.assertEqual(self.only_call("files.create")["body"]["parents"], ["FOLD"])
        self.assertEqual(result.action, "created")


class TestImageMimes(DriveClientTestCase):
    def test_svg_and_png_mimes_are_pinned(self) -> None:
        self.assertEqual(guess_mime(Path("x.svg")), "image/svg+xml")
        self.assertEqual(guess_mime(Path("x.png")), "image/png")

    def test_unrelated_extension_not_mapped_to_image(self) -> None:
        self.assertNotIn(guess_mime(Path("x.pdf")), {"image/svg+xml", "image/png"})
