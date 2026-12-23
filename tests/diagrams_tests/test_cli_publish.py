"""diagrams render --publish google: real parser, stub pipeline, fake Drive."""

from __future__ import annotations

import unittest
import unittest.mock as mock
from pathlib import Path
from typing import Any

from core.cli_errors import ExitCode
from diagrams.agentic import build_agentic_capsule
from diagrams.cli import main
from drive.client import DriveClient
from tests.fakes.drive import FakeDriveService, drive_file
from tests.fixtures import TempDirMixin, capture_stderr, capture_stdout

SVG_MIME = "image/svg+xml"


class DiagramsPublishTestCase(TempDirMixin, unittest.TestCase):
    pipeline_rc = 0

    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeDriveService()
        self.client = DriveClient(self.fake, media_factory=lambda p, m: ("media", p, m))
        self.mmd = Path(self.tmpdir) / "d.mmd"
        self.mmd.write_text("graph TD; A-->B\n")
        self.out = str(Path(self.tmpdir) / "d.svg")
        self.pipeline_calls: list[str] = []

        pipeline = mock.patch("core.pipeline.run_pipeline", side_effect=self._stub_pipeline)
        pipeline.start()
        self.addCleanup(pipeline.stop)
        opener = mock.patch("drive.publish.open_client", return_value=self.client)
        self.open_client = opener.start()
        self.addCleanup(opener.stop)

    def _stub_pipeline(self, request: Any, *_: Any) -> int:
        """Write a real file to the requested output, as the renderer would."""
        self.pipeline_calls.append(request.output)
        if self.pipeline_rc == 0:
            Path(request.output).write_bytes(b"<svg/>")
        return self.pipeline_rc

    def run_cli(self, *extra: str) -> tuple[int, str, str]:
        argv = ["render", "--input", str(self.mmd), "--output", self.out, *extra]
        with capture_stdout() as out, capture_stderr() as err:
            rc = main(argv)
        return rc, out.getvalue(), err.getvalue()


class TestNoPublish(DiagramsPublishTestCase):
    def test_render_without_publish_makes_no_drive_use(self) -> None:
        rc, out, err = self.run_cli()

        self.assertEqual(rc, 0)
        self.assertEqual((out, err), ("", ""))
        self.assertEqual(self.pipeline_calls, [self.out])
        self.assertTrue(Path(self.out).is_file())
        self.open_client.assert_not_called()
        self.assertEqual(self.fake.calls, [])


class TestPublishDryRun(DiagramsPublishTestCase):
    def test_dry_run_makes_zero_drive_calls(self) -> None:
        rc, out, _ = self.run_cli("--publish", "google", "--publish-dry-run")

        self.assertEqual(rc, 0)
        self.assertEqual(self.fake.calls, [])
        self.open_client.assert_not_called()
        self.assertIn("would-upload", out)
        self.assertIn("name=d.svg", out)
        self.assertIn(f"mime={SVG_MIME}", out)
        self.assertIn("convert= ", out)

    def test_dry_run_shows_update_id(self) -> None:
        rc, out, _ = self.run_cli("--publish", "google", "--publish-dry-run", "--update", "ID1")

        self.assertEqual(rc, 0)
        self.assertIn("update=ID1", out)
        self.assertEqual(self.fake.calls, [])


class TestPublishCreate(DiagramsPublishTestCase):
    def test_publish_uploads_image_as_is(self) -> None:
        self.fake.responses["files.create"] = [drive_file("N1", "d.svg", mimeType=SVG_MIME)]

        rc, out, _ = self.run_cli("--publish", "google", "--folder-id", "FOLD")

        self.assertEqual(rc, 0)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.create"])
        call = self.fake.calls_to("files.create")[0]
        self.assertNotIn("mimeType", call["body"])
        self.assertEqual(call["body"]["name"], "d.svg")
        self.assertEqual(call["body"]["parents"], ["FOLD"])
        self.assertEqual(call["media_body"], ("media", self.out, SVG_MIME))
        self.assertIn("Published: created N1", out)

    def test_png_output_uses_png_mime(self) -> None:
        png = str(Path(self.tmpdir) / "d.png")
        self.fake.responses["files.create"] = [drive_file("N2", "d.png", mimeType="image/png")]
        argv = ["render", "--input", str(self.mmd), "--output", png, "--publish", "google"]

        with capture_stdout(), capture_stderr():
            rc = main(argv)

        self.assertEqual(rc, 0)
        self.assertEqual(self.fake.calls_to("files.create")[0]["media_body"][2], "image/png")


class TestPublishUpdate(DiagramsPublishTestCase):
    def test_update_issues_files_update_for_given_id(self) -> None:
        self.fake.responses["files.get"] = [drive_file("ID1", "d.svg", mimeType=SVG_MIME)]
        self.fake.responses["files.update"] = [drive_file("ID1", "d.svg", mimeType=SVG_MIME)]

        rc, out, _ = self.run_cli("--publish", "google", "--update", "ID1")

        self.assertEqual(rc, 0)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.get", "files.update"])
        self.assertEqual(self.fake.calls_to("files.get")[0]["fileId"], "ID1")
        self.assertEqual(self.fake.calls_to("files.update")[0]["fileId"], "ID1")
        self.assertEqual(self.fake.calls_to("files.create"), [])
        self.assertIn("Published: updated ID1", out)

    def test_update_of_wrong_type_exits_usage_without_updating(self) -> None:
        self.fake.responses["files.get"] = [drive_file("D1", "x.pdf", mimeType="application/pdf")]

        rc, _, err = self.run_cli("--publish", "google", "--update", "D1")

        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertIn("Error publishing:", err)
        self.assertEqual([n for n, _ in self.fake.calls], ["files.get"])


class TestUsageErrors(DiagramsPublishTestCase):
    def test_sub_flags_without_publish_exit_2_before_rendering(self) -> None:
        cases = [
            ("--folder-id", "FOLD"),
            ("--update", "ID1"),
            ("--profile", "test-profile"),
            ("--publish-dry-run",),
        ]
        for flags in cases:
            with self.subTest(flags=flags):
                rc, _, err = self.run_cli(*flags)
                self.assertEqual(rc, int(ExitCode.USAGE))
                self.assertIn("requires --publish", err)
        self.assertEqual(self.pipeline_calls, [])
        self.assertEqual(self.fake.calls, [])

    def test_update_with_folder_id_exits_2_before_rendering(self) -> None:
        rc, _, _ = self.run_cli("--publish", "google", "--update", "ID1", "--folder-id", "F")

        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertEqual(self.pipeline_calls, [])
        self.assertEqual(self.fake.calls, [])


class TestPublishFailures(DiagramsPublishTestCase):
    def test_no_publish_when_pipeline_fails(self) -> None:
        self.pipeline_rc = 1

        rc, _, _ = self.run_cli("--publish", "google")

        self.assertEqual(rc, 1)
        self.assertEqual(self.pipeline_calls, [self.out])
        self.open_client.assert_not_called()
        self.assertEqual(self.fake.calls, [])

    def test_non_cli_error_exits_5_without_traceback(self) -> None:
        self.fake.responses["files.create"] = [OSError("connection reset")]

        rc, _, err = self.run_cli("--publish", "google")

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertIn("Error publishing: connection reset", err)
        self.assertNotIn("Traceback", err)
        self.assertTrue(Path(self.out).is_file())


class TestCapsule(unittest.TestCase):
    def test_capsule_documents_publish_and_as_is_upload(self) -> None:
        capsule = build_agentic_capsule()

        self.assertIn("--publish google", capsule)
        self.assertIn("as-is", capsule)


if __name__ == "__main__":
    unittest.main()
