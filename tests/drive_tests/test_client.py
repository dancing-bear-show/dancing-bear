"""DriveClient: request bodies, query strings, and share permissions."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from core.cli_errors import ExitCode
from drive.client import (
    CONVERT_TARGETS,
    MIME_FOLDER,
    DriveClient,
    DriveError,
    guess_mime,
)
from tests.fakes.drive import FakeDriveService, drive_file

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _media(path: str, mime: str) -> tuple[str, str, str]:
    return ("media", path, mime)


class DriveClientTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.service = FakeDriveService()
        self.client = DriveClient(self.service, media_factory=_media)

    def make_file(self, name: str) -> str:
        path = self.dir / name
        path.write_bytes(b"data")
        return str(path)

    def only_call(self, key: str) -> dict[str, Any]:
        calls = self.service.calls_to(key)
        self.assertEqual(len(calls), 1, f"{key}: {self.service.calls}")
        return calls[0]


class TestRawUpload(DriveClientTestCase):
    def test_pdf_uploads_without_conversion(self) -> None:
        path = self.make_file("resume.pdf")
        self.service.responses["files.create"] = [drive_file("N1", "resume.pdf")]

        result = self.client.upload(path)

        call = self.only_call("files.create")
        self.assertEqual(call["body"], {"name": "resume.pdf"})
        self.assertNotIn("mimeType", call["body"])
        self.assertNotIn("parents", call["body"])
        self.assertEqual(call["media_body"], ("media", path, "application/pdf"))
        self.assertEqual((result.action, result.file.id), ("created", "N1"))
        self.assertTrue(result.file.web_view_link.endswith("/N1"))

    def test_docx_stays_docx(self) -> None:
        path = self.make_file("resume.docx")
        self.service.responses["files.create"] = [drive_file("N2", "resume.docx")]

        self.client.upload(path)

        call = self.only_call("files.create")
        self.assertNotIn("mimeType", call["body"])
        self.assertEqual(call["media_body"][2], DOCX_MIME)

    def test_folder_id_sets_parents(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.create"] = [drive_file()]

        self.client.upload(path, folder_id="FOLD")

        self.assertEqual(self.only_call("files.create")["body"]["parents"], ["FOLD"])

    def test_missing_file_raises_before_any_call(self) -> None:
        with self.assertRaises(DriveError) as ctx:
            self.client.upload(str(self.dir / "nope.pdf"))
        self.assertEqual(ctx.exception.code, ExitCode.NOT_FOUND)
        self.assertEqual(self.service.calls, [])

    def test_unknown_extension_falls_back_to_octet_stream(self) -> None:
        self.assertEqual(guess_mime(Path("blob.zzzunknown")), "application/octet-stream")


class TestConvertUpload(DriveClientTestCase):
    def test_convert_sets_google_mime_in_body(self) -> None:
        path = self.make_file("resume.docx")
        self.service.responses["files.create"] = [drive_file("D1", "resume.docx")]

        self.client.upload(path, convert="docs")

        call = self.only_call("files.create")
        self.assertEqual(call["body"]["mimeType"], CONVERT_TARGETS["docs"])
        # media keeps the native type; Drive converts server side
        self.assertEqual(call["media_body"][2], DOCX_MIME)

    def test_invalid_convert_target_rejected(self) -> None:
        path = self.make_file("a.pdf")
        with self.assertRaises(DriveError) as ctx:
            self.client.upload(path, convert="pdf")
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(self.service.calls, [])


class TestOverwrite(DriveClientTestCase):
    def test_existing_match_is_updated_not_duplicated(self) -> None:
        path = self.make_file("resume.pdf")
        self.service.responses["files.list"] = [{"files": [drive_file("OLD", "resume.pdf")]}]
        self.service.responses["files.update"] = [drive_file("OLD", "resume.pdf")]

        result = self.client.upload(path, folder_id="FOLD", overwrite=True)

        self.assertEqual(self.service.calls_to("files.create"), [])
        update = self.only_call("files.update")
        self.assertEqual(update["fileId"], "OLD")
        self.assertEqual(update["media_body"], ("media", path, "application/pdf"))
        self.assertEqual((result.action, result.file.id), ("updated", "OLD"))
        query = self.only_call("files.list")["q"]
        self.assertIn("name='resume.pdf'", query)
        self.assertIn("'FOLD' in parents", query)
        self.assertIn("mimeType='application/pdf'", query)
        self.assertNotIn("mimeType!=", query)

    def test_raw_overwrite_ignores_same_named_google_doc(self) -> None:
        path = self.make_file("resume.pdf")
        doc = drive_file("DOC", "resume.pdf", mimeType=CONVERT_TARGETS["docs"])
        self.service.responses["files.list"] = [{"files": [doc]}]
        self.service.responses["files.create"] = [drive_file("NEW", "resume.pdf")]

        result = self.client.upload(path, overwrite=True)

        self.assertEqual(self.service.calls_to("files.update"), [])
        self.assertEqual((result.action, result.file.id), ("created", "NEW"))

    def test_raw_overwrite_selects_exact_mime_match(self) -> None:
        path = self.make_file("resume.pdf")
        doc = drive_file("DOC", "resume.pdf", mimeType=CONVERT_TARGETS["docs"])
        self.service.responses["files.list"] = [{"files": [doc, drive_file("PDF", "resume.pdf")]}]
        self.service.responses["files.update"] = [drive_file("PDF", "resume.pdf")]

        self.client.upload(path, overwrite=True)

        self.assertEqual(self.only_call("files.update")["fileId"], "PDF")

    def test_no_match_creates(self) -> None:
        path = self.make_file("resume.pdf")
        self.service.responses["files.list"] = [{"files": []}]
        self.service.responses["files.create"] = [drive_file("NEW", "resume.pdf")]

        result = self.client.upload(path, overwrite=True)

        self.assertEqual(self.service.calls_to("files.update"), [])
        self.assertEqual(len(self.service.calls_to("files.create")), 1)
        self.assertEqual(result.action, "created")

    def test_without_overwrite_never_searches(self) -> None:
        path = self.make_file("resume.pdf")
        self.service.responses["files.create"] = [drive_file()]

        self.client.upload(path)

        self.assertEqual(self.service.calls_to("files.list"), [])
        self.assertEqual(self.service.calls_to("files.update"), [])

    def test_unfoldered_search_is_scoped_to_root(self) -> None:
        path = self.make_file("resume.pdf")
        self.service.responses["files.list"] = [{"files": []}]
        self.service.responses["files.create"] = [drive_file()]

        self.client.upload(path, overwrite=True)

        self.assertIn("'root' in parents", self.only_call("files.list")["q"])

    def test_convert_overwrite_matches_google_type(self) -> None:
        path = self.make_file("resume.docx")
        self.service.responses["files.list"] = [{"files": []}]
        self.service.responses["files.create"] = [drive_file()]

        self.client.upload(path, convert="docs", overwrite=True)

        query = self.only_call("files.list")["q"]
        self.assertIn(f"mimeType='{CONVERT_TARGETS['docs']}'", query)
        self.assertNotIn("mimeType!=", query)

    def test_quote_in_name_is_escaped(self) -> None:
        path = self.make_file("o'brien.pdf")
        self.service.responses["files.list"] = [{"files": []}]
        self.service.responses["files.create"] = [drive_file()]

        self.client.upload(path, overwrite=True)

        self.assertIn("name='o\\'brien.pdf'", self.only_call("files.list")["q"])


class TestShare(DriveClientTestCase):
    def test_anyone_permission_body(self) -> None:
        self.service.responses["permissions.create"] = [{"id": "anyoneWithLink"}]

        perm = self.client.share_anyone("F1")

        call = self.only_call("permissions.create")
        self.assertEqual(call["fileId"], "F1")
        self.assertEqual(call["body"], {"type": "anyone", "role": "reader"})
        self.assertNotIn("sendNotificationEmail", call)
        self.assertEqual(
            (perm.type, perm.role, perm.permission_id), ("anyone", "reader", "anyoneWithLink")
        )

    def test_anyone_commenter_allowed(self) -> None:
        self.client.share_anyone("F1", "commenter")
        self.assertEqual(self.only_call("permissions.create")["body"]["role"], "commenter")

    def test_anyone_writer_refused_without_api_call(self) -> None:
        with self.assertRaises(DriveError) as ctx:
            self.client.share_anyone("F1", "writer")
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(self.service.calls, [])

    def test_user_share_defaults_to_reader_and_notifies(self) -> None:
        self.client.share_user("F1", "a@example.com")

        call = self.only_call("permissions.create")
        self.assertEqual(
            call["body"], {"type": "user", "role": "reader", "emailAddress": "a@example.com"}
        )
        self.assertIs(call["sendNotificationEmail"], True)

    def test_user_share_explicit_writer(self) -> None:
        self.client.share_user("F1", "a@example.com", "writer")
        self.assertEqual(self.only_call("permissions.create")["body"]["role"], "writer")

    def test_user_share_invalid_role_rejected(self) -> None:
        with self.assertRaises(DriveError):
            self.client.share_user("F1", "a@example.com", "owner")
        self.assertEqual(self.service.calls, [])

    def test_list_permissions(self) -> None:
        perms = [{"id": "p1", "type": "anyone", "role": "reader"}]
        self.service.responses["permissions.list"] = [{"permissions": perms}]
        self.assertEqual(self.client.list_permissions("F1"), perms)
        self.assertEqual(self.only_call("permissions.list")["fileId"], "F1")


class TestFolders(DriveClientTestCase):
    def test_existing_folder_is_returned_not_recreated(self) -> None:
        self.service.responses["files.list"] = [
            {"files": [drive_file("FOLD", "Resumes", mimeType=MIME_FOLDER)]}
        ]

        result = self.client.ensure_folder("Resumes")

        self.assertFalse(result.created)
        self.assertEqual(result.file.id, "FOLD")
        self.assertEqual(self.service.calls_to("files.create"), [])
        query = self.only_call("files.list")["q"]
        self.assertIn("name='Resumes'", query)
        self.assertIn(f"mimeType='{MIME_FOLDER}'", query)

    def test_missing_folder_is_created(self) -> None:
        self.service.responses["files.list"] = [{"files": []}]
        self.service.responses["files.create"] = [
            drive_file("NEWF", "Resumes", mimeType=MIME_FOLDER)
        ]

        result = self.client.ensure_folder("Resumes", parent_id="PAR")

        self.assertTrue(result.created)
        call = self.only_call("files.create")
        self.assertEqual(
            call["body"], {"name": "Resumes", "mimeType": MIME_FOLDER, "parents": ["PAR"]}
        )
        self.assertIn("'PAR' in parents", self.only_call("files.list")["q"])

    def test_second_call_creates_nothing_more(self) -> None:
        self.service.responses["files.list"] = [
            {"files": []},
            {"files": [drive_file("NEWF", "Resumes", mimeType=MIME_FOLDER)]},
        ]
        self.service.responses["files.create"] = [
            drive_file("NEWF", "Resumes", mimeType=MIME_FOLDER)
        ]

        first = self.client.ensure_folder("Resumes")
        second = self.client.ensure_folder("Resumes")

        self.assertEqual((first.created, second.created), (True, False))
        self.assertEqual(first.file.id, second.file.id)
        self.assertEqual(len(self.service.calls_to("files.create")), 1)


class TestList(DriveClientTestCase):
    def test_folder_filter_and_limit(self) -> None:
        self.service.responses["files.list"] = [{"files": [drive_file("A"), drive_file("B")]}]

        files = self.client.list_files("FOLD", limit=2)

        self.assertEqual([f.id for f in files], ["A", "B"])
        call = self.only_call("files.list")
        self.assertIn("'FOLD' in parents", call["q"])
        self.assertIn("trashed=false", call["q"])
        self.assertEqual(call["pageSize"], 2)

    def test_no_folder_has_no_parent_clause(self) -> None:
        self.service.responses["files.list"] = [{"files": []}]
        self.client.list_files()
        self.assertNotIn("in parents", self.only_call("files.list")["q"])

    def test_paginates_until_limit(self) -> None:
        self.service.responses["files.list"] = [
            {"files": [drive_file("A"), drive_file("B")], "nextPageToken": "T1"},
            {"files": [drive_file("C"), drive_file("D")]},
        ]

        files = self.client.list_files(limit=3)

        self.assertEqual([f.id for f in files], ["A", "B", "C"])
        calls = self.service.calls_to("files.list")
        self.assertEqual([c["pageToken"] for c in calls], [None, "T1"])
        self.assertEqual(calls[1]["pageSize"], 1)

    def test_negative_limit_rejected(self) -> None:
        with self.assertRaises(DriveError):
            self.client.list_files(limit=-1)


class TestErrors(DriveClientTestCase):
    def test_google_client_errors_become_drive_error(self) -> None:
        http_error = type("HttpError", (Exception,), {"__module__": "googleapiclient.errors"})

        class Boom:
            def execute(self) -> None:
                raise http_error("403 forbidden")

        class Files:
            def list(self, **_kw: Any) -> Boom:
                return Boom()

        class Service:
            def files(self) -> Files:
                return Files()

        with self.assertRaises(DriveError) as ctx:
            DriveClient(Service()).list_files()
        self.assertIn("403 forbidden", str(ctx.exception))

    def test_other_exceptions_propagate_unchanged(self) -> None:
        class Boom:
            def execute(self) -> None:
                raise KeyError("bug")

        class Files:
            def list(self, **_kw: Any) -> Boom:
                return Boom()

        class Service:
            def files(self) -> Files:
                return Files()

        with self.assertRaises(KeyError):
            DriveClient(Service()).list_files()


if __name__ == "__main__":
    unittest.main()
