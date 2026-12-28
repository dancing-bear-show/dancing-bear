"""slides generate --publish google: real parser, stub generator, fake Drive."""

from __future__ import annotations

import types
import unittest
import unittest.mock as mock
from pathlib import Path
from typing import Any

from core.cli_errors import ExitCode
from drive.client import CONVERT_TARGETS, DriveClient
from slides.agentic import build_agentic_capsule
from slides.cli import main
from tests.fakes.drive import FakeDriveService, drive_file
from tests.fixtures import TempDirMixin, capture_stderr, capture_stdout

SLIDES_MIME = CONVERT_TARGETS["slides"]
SHEETS_MIME = CONVERT_TARGETS["sheets"]


class _StubGenerator:
    """Stands in for SlideGenerator; writes a real file to the output path."""

    generated: list[str] = []

    def __init__(self, template_path: str | None = None) -> None:
        self.template_path = template_path

    def generate(self, deck: object, output_path: str) -> str:
        Path(output_path).write_bytes(b"pptx-bytes")
        type(self).generated.append(output_path)
        return output_path


class SlidesPublishTestCase(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        _StubGenerator.generated = []
        self.fake = FakeDriveService()
        self.client = DriveClient(self.fake, media_factory=lambda p, m: ("media", p, m))
        self.yaml = Path(self.tmpdir) / "deck.yaml"
        self.yaml.write_text("title: T\n")
        self.out = str(Path(self.tmpdir) / "deck.pptx")

        deck = mock.MagicMock()
        deck.template_path = None
        patches: list[Any] = [
            mock.patch("slides.cli.load_deck_from_yaml", return_value=deck),
            mock.patch.dict(
                "sys.modules",
                {"slides.generator": types.SimpleNamespace(SlideGenerator=_StubGenerator)},
            ),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        opener = mock.patch("drive.publish.open_client", return_value=self.client)
        self.open_client = opener.start()
        self.addCleanup(opener.stop)

    def run_cli(self, *extra: str) -> tuple[int, str, str]:
        argv = ["generate", str(self.yaml), "-o", self.out, "-t", "t.pptx", *extra]
        with capture_stdout() as out, capture_stderr() as err:
            rc = main(argv)
        return rc, out.getvalue(), err.getvalue()


class TestNoPublish(SlidesPublishTestCase):
    def test_default_output_unchanged_and_no_drive_use(self) -> None:
        rc, out, err = self.run_cli()

        self.assertEqual(rc, 0)
        self.assertEqual(out, f"Generated: {self.out}\n")
        self.assertEqual(err, "")
        self.assertTrue(Path(self.out).is_file())
        self.open_client.assert_not_called()
        self.assertEqual(self.fake.calls, [])


class TestPublishDryRun(SlidesPublishTestCase):
    def test_dry_run_makes_zero_drive_calls(self) -> None:
        rc, out, _ = self.run_cli("--publish", "google", "--publish-dry-run")

        self.assertEqual(rc, 0)
        self.assertEqual(self.fake.calls, [])
        self.open_client.assert_not_called()
        self.assertIn(f"Generated: {self.out}", out)
        self.assertIn("would-upload", out)
        self.assertIn("name=deck.pptx", out)
        self.assertIn("convert=slides", out)

    def test_dry_run_shows_update_id(self) -> None:
        rc, out, _ = self.run_cli("--publish", "google", "--publish-dry-run", "--update", "ID1")

        self.assertEqual(rc, 0)
        self.assertIn("update=ID1", out)
        self.assertEqual(self.fake.calls, [])


class TestPublishCreate(SlidesPublishTestCase):
    def test_publish_creates_google_slides_file(self) -> None:
        self.fake.responses["files.create"] = [drive_file("N1", "deck", mimeType=SLIDES_MIME)]

        rc, out, _ = self.run_cli("--publish", "google", "--folder-id", "FOLD")

        self.assertEqual(rc, 0)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.create"])
        body = self.fake.calls_to("files.create")[0]["body"]
        self.assertEqual(body["mimeType"], SLIDES_MIME)
        self.assertEqual(body["name"], "deck.pptx")
        self.assertEqual(body["parents"], ["FOLD"])
        self.assertIn("Published: created N1 https://drive.example/view/N1", out)

    def test_profile_is_forwarded_to_open_client(self) -> None:
        self.fake.responses["files.create"] = [drive_file("N1", "deck")]

        with mock.patch("drive.publish._require_profile"):
            rc, _, _ = self.run_cli("--publish", "google", "--profile", "test-profile")

        self.assertEqual(rc, 0)
        self.open_client.assert_called_once_with("test-profile")


class TestPublishUpdate(SlidesPublishTestCase):
    def test_update_issues_files_update_for_given_id(self) -> None:
        self.fake.responses["files.get"] = [drive_file("ID1", "deck", mimeType=SLIDES_MIME)]
        self.fake.responses["files.update"] = [drive_file("ID1", "deck", mimeType=SLIDES_MIME)]

        rc, out, _ = self.run_cli("--publish", "google", "--update", "ID1")

        self.assertEqual(rc, 0)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.get", "files.update"])
        self.assertEqual(self.fake.calls_to("files.get")[0]["fileId"], "ID1")
        self.assertEqual(self.fake.calls_to("files.update")[0]["fileId"], "ID1")
        self.assertEqual(self.fake.calls_to("files.create"), [])
        self.assertIn("Published: updated ID1", out)

    def test_update_of_wrong_type_exits_usage_without_updating(self) -> None:
        self.fake.responses["files.get"] = [drive_file("S1", "sheet", mimeType=SHEETS_MIME)]

        rc, _, err = self.run_cli("--publish", "google", "--update", "S1")

        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertIn("Error publishing:", err)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.get"])

    def test_update_of_missing_id_exits_network_error(self) -> None:
        err_cls = type("HttpError", (Exception,), {"__module__": "googleapiclient.errors"})
        self.fake.responses["files.get"] = [err_cls("404 not found")]

        rc, out, err = self.run_cli("--publish", "google", "--update", "NOPE")

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertIn(f"Generated: {self.out}", out)
        self.assertIn("Error publishing:", err)
        self.assertEqual(self.fake.calls_to("files.update"), [])


class TestUsageErrors(SlidesPublishTestCase):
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
        rc, _, err = self.run_cli("--publish", "google", "--update", "ID1", "--folder-id", "F")

        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertIn("--update", err)
        self.assertEqual(_StubGenerator.generated, [])
        self.assertEqual(self.fake.calls, [])


class TestPublishFailures(SlidesPublishTestCase):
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
        self.assertIn("Error generating slides: boom", err)
        self.open_client.assert_not_called()
        self.assertEqual(self.fake.calls, [])


class TestCapsule(unittest.TestCase):
    def test_capsule_documents_publish(self) -> None:
        capsule = build_agentic_capsule()

        self.assertIn("--publish google", capsule)
        self.assertIn("--update", capsule)


if __name__ == "__main__":
    unittest.main()
