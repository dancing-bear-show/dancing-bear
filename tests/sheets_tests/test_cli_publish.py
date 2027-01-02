"""sheets generate --publish google: real parser, stub generator, fake Drive."""

from __future__ import annotations

import types
import unittest
import unittest.mock as mock
from pathlib import Path

from core.cli_errors import ExitCode
from drive.client import CONVERT_TARGETS, DriveClient
from sheets.agentic import build_agentic_capsule
from sheets.cli import main
from tests.fakes.drive import FakeDriveService, drive_file
from tests.fixtures import TempDirMixin, capture_stderr, capture_stdout

SHEETS_MIME = CONVERT_TARGETS["sheets"]
SLIDES_MIME = CONVERT_TARGETS["slides"]


class _StubGenerator:
    """Stands in for SheetGenerator; writes a real file to the output path."""

    generated: list[str] = []

    def generate(self, workbook: object, output_path: str) -> str:
        Path(output_path).write_bytes(b"xlsx-bytes")
        type(self).generated.append(output_path)
        return output_path


def _stub_generator_module() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        SheetGenerator=_StubGenerator,
        load_workbook_from_yaml=lambda path: mock.MagicMock(),
    )


class SheetsPublishTestCase(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        _StubGenerator.generated = []
        self.fake = FakeDriveService()
        self.client = DriveClient(self.fake, media_factory=lambda p, m: ("media", p, m))
        self.yaml = Path(self.tmpdir) / "book.yaml"
        self.yaml.write_text("title: T\n")
        self.out = str(Path(self.tmpdir) / "book.xlsx")

        modules = mock.patch.dict("sys.modules", {"sheets.generator": _stub_generator_module()})
        modules.start()
        self.addCleanup(modules.stop)
        opener = mock.patch("drive.publish.open_client", return_value=self.client)
        self.open_client = opener.start()
        self.addCleanup(opener.stop)

    def run_cli(self, *extra: str) -> tuple[int, str, str]:
        argv = ["generate", str(self.yaml), "-o", self.out, *extra]
        with capture_stdout() as out, capture_stderr() as err:
            rc = main(argv)
        return rc, out.getvalue(), err.getvalue()


class TestNoPublish(SheetsPublishTestCase):
    def test_default_output_unchanged_and_no_drive_use(self) -> None:
        rc, out, err = self.run_cli()

        self.assertEqual(rc, 0)
        self.assertEqual(out, f"Generated: {self.out}\n")
        self.assertEqual(err, "")
        self.assertTrue(Path(self.out).is_file())
        self.open_client.assert_not_called()
        self.assertEqual(self.fake.calls, [])


class TestPublishDryRun(SheetsPublishTestCase):
    def test_dry_run_makes_zero_drive_calls(self) -> None:
        rc, out, _ = self.run_cli("--publish", "google", "--publish-dry-run")

        self.assertEqual(rc, 0)
        self.assertEqual(self.fake.calls, [])
        self.open_client.assert_not_called()
        self.assertIn("would-upload", out)
        self.assertIn("name=book.xlsx", out)
        self.assertIn("convert=sheets", out)

    def test_dry_run_shows_update_id(self) -> None:
        rc, out, _ = self.run_cli("--publish", "google", "--publish-dry-run", "--update", "ID1")

        self.assertEqual(rc, 0)
        self.assertIn("update=ID1", out)
        self.assertEqual(self.fake.calls, [])


class TestPublishCreate(SheetsPublishTestCase):
    def test_publish_creates_google_sheets_file(self) -> None:
        self.fake.responses["files.create"] = [drive_file("N1", "book", mimeType=SHEETS_MIME)]

        rc, out, _ = self.run_cli("--publish", "google")

        self.assertEqual(rc, 0)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.create"])
        body = self.fake.calls_to("files.create")[0]["body"]
        self.assertEqual(body["mimeType"], SHEETS_MIME)
        self.assertEqual(body["name"], "book.xlsx")
        self.assertNotIn("parents", body)
        self.assertIn("Published: created N1", out)

    def test_folder_id_sets_parent(self) -> None:
        self.fake.responses["files.create"] = [drive_file("N1", "book")]

        rc, _, _ = self.run_cli("--publish", "google", "--folder-id", "FOLD")

        self.assertEqual(rc, 0)
        self.assertEqual(self.fake.calls_to("files.create")[0]["body"]["parents"], ["FOLD"])


class TestPublishUpdate(SheetsPublishTestCase):
    def test_update_issues_files_update_for_given_id(self) -> None:
        self.fake.responses["files.get"] = [drive_file("ID1", "book", mimeType=SHEETS_MIME)]
        self.fake.responses["files.update"] = [drive_file("ID1", "book", mimeType=SHEETS_MIME)]

        rc, out, _ = self.run_cli("--publish", "google", "--update", "ID1")

        self.assertEqual(rc, 0)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.get", "files.update"])
        self.assertEqual(self.fake.calls_to("files.get")[0]["fileId"], "ID1")
        self.assertEqual(self.fake.calls_to("files.update")[0]["fileId"], "ID1")
        self.assertEqual(self.fake.calls_to("files.create"), [])
        self.assertIn("Published: updated ID1", out)

    def test_update_of_wrong_type_exits_usage_without_updating(self) -> None:
        self.fake.responses["files.get"] = [drive_file("P1", "deck", mimeType=SLIDES_MIME)]

        rc, _, err = self.run_cli("--publish", "google", "--update", "P1")

        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertIn("Error publishing:", err)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.get"])

    def test_update_of_missing_id_exits_network_error(self) -> None:
        err_cls = type("HttpError", (Exception,), {"__module__": "googleapiclient.errors"})
        self.fake.responses["files.get"] = [err_cls("404 not found")]

        rc, _, err = self.run_cli("--publish", "google", "--update", "NOPE")

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertIn("Error publishing:", err)
        self.assertEqual(self.fake.calls_to("files.update"), [])


class TestUsageErrors(SheetsPublishTestCase):
    def test_sub_flags_without_publish_exit_2_before_generation(self) -> None:
        cases = [
            ("--folder-id", "FOLD"),
            ("--update", "ID1"),
            ("--profile", "test-profile"),
            ("--publish-dry-run",),
        ]
        for flags in cases:
            with self.subTest(flags=flags):
                rc, out, err = self.run_cli(*flags)
                self.assertEqual(rc, int(ExitCode.USAGE))
                self.assertIn("requires --publish", err)
                self.assertEqual(out, "")
        self.assertEqual(_StubGenerator.generated, [])
        self.assertFalse(Path(self.out).exists())
        self.assertEqual(self.fake.calls, [])

    def test_update_with_folder_id_exits_2_before_generation(self) -> None:
        rc, _, _ = self.run_cli("--publish", "google", "--update", "ID1", "--folder-id", "F")

        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertEqual(_StubGenerator.generated, [])
        self.assertEqual(self.fake.calls, [])


class TestPublishFailures(SheetsPublishTestCase):
    def test_non_cli_error_exits_5_without_traceback(self) -> None:
        self.fake.responses["files.create"] = [OSError("connection reset")]

        rc, out, err = self.run_cli("--publish", "google")

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertIn("Error publishing: connection reset", err)
        self.assertNotIn("Traceback", err)
        self.assertIn("Generated:", out)
        self.assertTrue(Path(self.out).is_file())

    def test_generation_failure_exits_1_and_does_not_publish(self) -> None:
        with mock.patch.object(_StubGenerator, "generate", side_effect=RuntimeError("boom")):
            rc, _, err = self.run_cli("--publish", "google")

        self.assertEqual(rc, 1)
        self.assertIn("Error generating spreadsheet: boom", err)
        self.open_client.assert_not_called()
        self.assertEqual(self.fake.calls, [])


class TestCapsule(unittest.TestCase):
    def test_capsule_documents_publish(self) -> None:
        capsule = build_agentic_capsule()

        self.assertIn("--publish google", capsule)
        self.assertIn("--update", capsule)


if __name__ == "__main__":
    unittest.main()
