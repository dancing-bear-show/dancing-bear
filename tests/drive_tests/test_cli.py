"""drive CLI: argument handling, dry-run, and wiring to DriveClient."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path
from typing import Any

from core.cli_errors import ExitCode
from drive.cli import main
from drive.client import MIME_FOLDER, DriveClient
from tests.fakes.drive import FakeDriveService, drive_file


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class DriveCLITestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.service = FakeDriveService()
        client = DriveClient(self.service, media_factory=lambda p, m: ("media", p, m))
        patcher = mock.patch("drive.cli._open_client", return_value=client)
        self.open_client = patcher.start()
        self.addCleanup(patcher.stop)

    def make_file(self, name: str) -> str:
        path = self.dir / name
        path.write_bytes(b"data")
        return str(path)

    def rows(self, stdout: str) -> list[dict[str, Any]]:
        parsed: list[dict[str, Any]] = json.loads(stdout)
        return parsed


class TestUpload(DriveCLITestCase):
    def test_pdf_upload_prints_id_name_link_and_sends_no_conversion(self) -> None:
        path = self.make_file("resume.pdf")
        self.service.responses["files.create"] = [drive_file("N1", "resume.pdf")]

        rc, out, _ = _run(["upload", path])

        self.assertEqual(rc, 0)
        row = self.rows(out)[0]
        self.assertEqual(row["id"], "N1")
        self.assertEqual(row["name"], "resume.pdf")
        self.assertEqual(row["webViewLink"], "https://drive.example/view/N1")
        body = self.service.calls_to("files.create")[0]["body"]
        self.assertNotIn("mimeType", body)

    def test_convert_flag_reaches_body(self) -> None:
        path = self.make_file("resume.docx")
        self.service.responses["files.create"] = [drive_file("D1", "resume.docx")]

        rc, _, _ = _run(["upload", path, "--convert", "docs"])

        self.assertEqual(rc, 0)
        body = self.service.calls_to("files.create")[0]["body"]
        self.assertEqual(body["mimeType"], "application/vnd.google-apps.document")

    def test_overwrite_updates_existing(self) -> None:
        path = self.make_file("resume.pdf")
        self.service.responses["files.list"] = [{"files": [drive_file("OLD", "resume.pdf")]}]
        self.service.responses["files.update"] = [drive_file("OLD", "resume.pdf")]

        rc, out, _ = _run(["upload", path, "--overwrite"])

        self.assertEqual(rc, 0)
        self.assertEqual(self.rows(out)[0]["action"], "updated")
        self.assertEqual(self.service.calls_to("files.create"), [])
        self.assertEqual(self.service.calls_to("files.update")[0]["fileId"], "OLD")

    def test_folder_name_is_ensured_then_used_as_parent(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.list"] = [
            {"files": [drive_file("FOLD", "Resumes", mimeType=MIME_FOLDER)]}
        ]
        self.service.responses["files.create"] = [drive_file("N1", "a.pdf")]

        rc, _, _ = _run(["upload", path, "--folder", "Resumes"])

        self.assertEqual(rc, 0)
        self.assertEqual(self.service.calls_to("files.create")[0]["body"]["parents"], ["FOLD"])

    def test_folder_id_skips_folder_lookup(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.create"] = [drive_file()]

        _run(["upload", path, "--folder-id", "FOLD"])

        self.assertEqual(self.service.calls_to("files.list"), [])
        self.assertEqual(self.service.calls_to("files.create")[0]["body"]["parents"], ["FOLD"])

    def test_folder_and_folder_id_conflict(self) -> None:
        path = self.make_file("a.pdf")
        rc, _, err = _run(["upload", path, "--folder", "X", "--folder-id", "Y"])
        self.assertEqual(rc, ExitCode.USAGE)
        self.assertIn("only one of", err)
        self.assertEqual(self.service.calls, [])

    def test_share_anyone_after_upload_defaults_to_reader(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.create"] = [drive_file("N1")]

        rc, out, _ = _run(["upload", path, "--share", "anyone"])

        self.assertEqual(rc, 0)
        perm = self.service.calls_to("permissions.create")[0]
        self.assertEqual(perm["fileId"], "N1")
        self.assertEqual(perm["body"], {"type": "anyone", "role": "reader"})
        self.assertEqual(self.rows(out)[0]["shared"], "anyone:reader")

    def test_share_email_after_upload(self) -> None:
        path = self.make_file("a.pdf")
        self.service.responses["files.create"] = [drive_file("N1")]

        _run(["upload", path, "--share", "a@example.com", "--role", "commenter"])

        perm = self.service.calls_to("permissions.create")[0]
        self.assertEqual(perm["body"]["emailAddress"], "a@example.com")
        self.assertEqual(perm["body"]["role"], "commenter")

    def test_share_anyone_writer_refused(self) -> None:
        path = self.make_file("a.pdf")
        rc, _, err = _run(["upload", path, "--share", "anyone", "--role", "writer"])
        self.assertEqual(rc, ExitCode.USAGE)
        self.assertIn("anyone allows only", err)
        self.assertEqual(self.service.calls, [])

    def test_missing_file_fails_before_any_call(self) -> None:
        rc, _, err = _run(["upload", str(self.dir / "nope.pdf")])
        self.assertEqual(rc, ExitCode.NOT_FOUND)
        self.assertIn("file not found", err)
        self.assertEqual(self.service.calls, [])

    def test_missing_second_file_fails_before_first_upload(self) -> None:
        good = self.make_file("a.pdf")
        rc, _, _ = _run(["upload", good, str(self.dir / "nope.pdf")])
        self.assertEqual(rc, ExitCode.NOT_FOUND)
        self.assertEqual(self.service.calls, [])

    def test_multiple_paths_each_uploaded(self) -> None:
        a, b = self.make_file("a.pdf"), self.make_file("b.docx")
        self.service.responses["files.create"] = [
            drive_file("A", "a.pdf"),
            drive_file("B", "b.docx"),
        ]

        rc, out, _ = _run(["upload", a, b])

        self.assertEqual(rc, 0)
        self.assertEqual([r["id"] for r in self.rows(out)], ["A", "B"])
        names = [c["body"]["name"] for c in self.service.calls_to("files.create")]
        self.assertEqual(names, ["a.pdf", "b.docx"])


class TestDryRun(DriveCLITestCase):
    def test_upload_dry_run_makes_no_calls_and_never_authenticates(self) -> None:
        path = self.make_file("resume.pdf")

        rc, out, _ = _run(
            ["upload", path, "--folder", "Resumes", "--overwrite", "--share", "anyone", "--dry-run"]
        )

        self.assertEqual(rc, 0)
        self.assertEqual(self.service.calls, [])
        self.open_client.assert_not_called()
        row = self.rows(out)[0]
        self.assertEqual(row["action"], "would-upload")
        self.assertEqual(row["name"], "resume.pdf")
        self.assertEqual(row["mime"], "application/pdf")
        self.assertEqual(row["folder"], "Resumes")
        self.assertEqual(row["share"], "anyone:reader")
        self.assertTrue(row["overwrite"])

    def test_upload_dry_run_still_rejects_missing_file(self) -> None:
        rc, _, _ = _run(["upload", str(self.dir / "nope.pdf"), "--dry-run"])
        self.assertEqual(rc, ExitCode.NOT_FOUND)
        self.open_client.assert_not_called()

    def test_mkdir_dry_run(self) -> None:
        rc, out, _ = _run(["mkdir", "Resumes", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.rows(out)[0]["action"], "would-ensure-folder")
        self.assertEqual(self.service.calls, [])
        self.open_client.assert_not_called()

    def test_share_dry_run(self) -> None:
        rc, out, _ = _run(["share", "F1", "--anyone", "--dry-run"])
        self.assertEqual(rc, 0)
        row = self.rows(out)[0]
        self.assertEqual(
            (row["action"], row["share"], row["role"]), ("would-share", "anyone", "reader")
        )
        self.assertEqual(self.service.calls, [])
        self.open_client.assert_not_called()


class TestMkdir(DriveCLITestCase):
    def test_creates_when_absent(self) -> None:
        self.service.responses["files.list"] = [{"files": []}]
        self.service.responses["files.create"] = [
            drive_file("NEWF", "Resumes", mimeType=MIME_FOLDER)
        ]

        rc, out, _ = _run(["mkdir", "Resumes", "--parent-id", "PAR"])

        self.assertEqual(rc, 0)
        self.assertEqual(self.rows(out)[0]["action"], "created")
        body = self.service.calls_to("files.create")[0]["body"]
        self.assertEqual(body["parents"], ["PAR"])

    def test_idempotent_when_present(self) -> None:
        self.service.responses["files.list"] = [
            {"files": [drive_file("FOLD", "Resumes", mimeType=MIME_FOLDER)]}
        ]

        rc, out, _ = _run(["mkdir", "Resumes"])

        self.assertEqual(rc, 0)
        row = self.rows(out)[0]
        self.assertEqual((row["action"], row["id"]), ("exists", "FOLD"))
        self.assertEqual(self.service.calls_to("files.create"), [])


class TestShare(DriveCLITestCase):
    def test_anyone_default_reader(self) -> None:
        self.service.responses["permissions.create"] = [{"id": "anyoneWithLink"}]

        rc, out, _ = _run(["share", "F1", "--anyone"])

        self.assertEqual(rc, 0)
        call = self.service.calls_to("permissions.create")[0]
        self.assertEqual(call["body"], {"type": "anyone", "role": "reader"})
        self.assertNotIn("sendNotificationEmail", call)
        row = self.rows(out)[0]
        self.assertEqual((row["type"], row["role"]), ("anyone", "reader"))

    def test_email_default_reader_with_notification(self) -> None:
        rc, _, _ = _run(["share", "F1", "--email", "a@example.com"])

        self.assertEqual(rc, 0)
        call = self.service.calls_to("permissions.create")[0]
        self.assertEqual(call["body"]["role"], "reader")
        self.assertEqual(call["body"]["type"], "user")
        self.assertIs(call["sendNotificationEmail"], True)

    def test_requires_exactly_one_target(self) -> None:
        for argv in (["share", "F1"], ["share", "F1", "--anyone", "--email", "a@example.com"]):
            with self.subTest(argv=argv):
                rc, _, err = _run(argv)
                self.assertEqual(rc, ExitCode.USAGE)
                self.assertIn("exactly one", err)
        self.assertEqual(self.service.calls, [])

    def test_anyone_writer_refused(self) -> None:
        rc, _, _ = _run(["share", "F1", "--anyone", "--role", "writer"])
        self.assertEqual(rc, ExitCode.USAGE)
        self.assertEqual(self.service.calls, [])

    def test_email_writer_allowed_when_explicit(self) -> None:
        rc, _, _ = _run(["share", "F1", "--email", "a@example.com", "--role", "writer"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.service.calls_to("permissions.create")[0]["body"]["role"], "writer")


class TestList(DriveCLITestCase):
    def test_lists_folder_with_limit(self) -> None:
        self.service.responses["files.list"] = [{"files": [drive_file("A", "a.pdf")]}]

        rc, out, _ = _run(["list", "--folder-id", "FOLD", "--limit", "5"])

        self.assertEqual(rc, 0)
        self.assertEqual(self.rows(out)[0]["id"], "A")
        call = self.service.calls_to("files.list")[0]
        self.assertIn("'FOLD' in parents", call["q"])
        self.assertEqual(call["pageSize"], 5)

    def test_empty_prints_empty_json_list(self) -> None:
        self.service.responses["files.list"] = [{"files": []}]
        rc, out, err = _run(["list"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [])
        self.assertIn("No files found", err)


if __name__ == "__main__":
    unittest.main()
