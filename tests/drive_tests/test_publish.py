"""Shared publish helpers: core.publish_args flags/validation and drive.publish upload."""

from __future__ import annotations

import argparse
import sys
import unittest
import unittest.mock as mock
from pathlib import Path
from typing import Any

from core.cli_errors import AuthError, ConfigError, ExitCode, NotFoundError
from core.cli_framework import CLIApp
from core.publish_args import (
    PUBLISH_TARGET,
    PublishOptions,
    check_publish_args,
    publish_if_requested,
    publish_options,
)
from drive.client import DriveClient, DriveError
from drive.publish import (
    _require_profile,
    _transport_errors,
    open_client,
    publish_file,
    publish_generated,
)
from tests.fakes.drive import FakeDriveService, drive_file
from tests.fixtures import TempDirMixin, capture_stderr, capture_stdout


def _ns(**kwargs: object) -> argparse.Namespace:
    return argparse.Namespace(**kwargs)


def _media(path: str, mime: str) -> tuple[str, str, str]:
    return ("media", path, mime)


class TestPublishOptions(unittest.TestCase):
    def test_from_args_defaults_when_fields_missing(self) -> None:
        self.assertEqual(PublishOptions.from_args(_ns()), PublishOptions())

    def test_from_args_maps_dests(self) -> None:
        args = _ns(
            publish="google",
            folder_id="FOLD",
            update_file_id="ID1",
            profile="test-profile",
            publish_dry_run=True,
        )

        opts = PublishOptions.from_args(args)

        self.assertEqual(
            opts,
            PublishOptions(
                publish="google",
                folder_id="FOLD",
                update_file_id="ID1",
                profile="test-profile",
                dry_run=True,
            ),
        )

    def test_target_constant(self) -> None:
        self.assertEqual(PUBLISH_TARGET, "google")


class TestPublishOptionsDecorator(unittest.TestCase):
    def _app(self) -> CLIApp:
        app = CLIApp("t", "test", add_common_args=False)

        @app.command("go", help="go")
        @publish_options(app)
        def cmd_go(args) -> int:
            return 0

        return app

    def test_registers_all_publish_flags(self) -> None:
        parser = self._app().build_parser()

        args = parser.parse_args(
            [
                "go",
                "--publish",
                "google",
                "--folder-id",
                "FOLD",
                "--profile",
                "test-profile",
                "--publish-dry-run",
            ]
        )

        self.assertEqual(args.publish, "google")
        self.assertEqual(args.folder_id, "FOLD")
        self.assertEqual(args.profile, "test-profile")
        self.assertIs(args.publish_dry_run, True)
        self.assertIsNone(args.update_file_id)

    def test_update_flag_uses_update_file_id_dest(self) -> None:
        args = self._app().build_parser().parse_args(["go", "--publish", "google", "--update", "X"])

        self.assertEqual(args.update_file_id, "X")

    def test_defaults_do_not_publish(self) -> None:
        args = self._app().build_parser().parse_args(["go"])

        self.assertIsNone(args.publish)
        self.assertIs(args.publish_dry_run, False)

    def test_unknown_publish_target_is_rejected(self) -> None:
        with capture_stderr(), self.assertRaises(SystemExit) as ctx:
            self._app().build_parser().parse_args(["go", "--publish", "dropbox"])

        self.assertEqual(ctx.exception.code, 2)

    def test_decorator_returns_function_unchanged(self) -> None:
        app = CLIApp("t", "test", add_common_args=False)

        def handler(args) -> int:
            return 7

        self.assertIs(publish_options(app)(handler), handler)


class TestCheckPublishArgs(unittest.TestCase):
    def test_no_flags_is_ok(self) -> None:
        with capture_stderr() as err:
            self.assertEqual(check_publish_args(_ns()), 0)
        self.assertEqual(err.getvalue(), "")

    def test_orphan_sub_flags_are_usage_errors(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "--folder-id": {"folder_id": "FOLD"},
            "--update": {"update_file_id": "ID1"},
            "--profile": {"profile": "test-profile"},
            "--publish-dry-run": {"publish_dry_run": True},
        }
        for flag, fields in cases.items():
            with self.subTest(flag=flag), capture_stderr() as err:
                self.assertEqual(check_publish_args(_ns(**fields)), int(ExitCode.USAGE))
                self.assertIn(flag, err.getvalue())
                self.assertIn("--publish", err.getvalue())

    def test_update_with_folder_id_is_usage_error(self) -> None:
        args = _ns(publish="google", update_file_id="ID1", folder_id="FOLD")

        with capture_stderr() as err:
            self.assertEqual(check_publish_args(args), int(ExitCode.USAGE))

        self.assertIn("--update", err.getvalue())
        self.assertIn("--folder-id", err.getvalue())

    def test_empty_update_or_folder_id_is_usage_error(self) -> None:
        cases = {
            "--update": {"update_file_id": ""},
            "--folder-id": {"folder_id": "  "},
        }
        for flag, fields in cases.items():
            for publish in (None, "google"):
                args = _ns(publish=publish, **fields)
                with self.subTest(flag=flag, publish=publish), capture_stderr() as err:
                    self.assertEqual(check_publish_args(args), int(ExitCode.USAGE))
                    self.assertIn(flag, err.getvalue())

    def test_valid_publish_combinations_are_ok(self) -> None:
        combos: list[dict[str, Any]] = [
            {"publish": "google"},
            {"publish": "google", "folder_id": "FOLD"},
            {"publish": "google", "update_file_id": "ID1"},
            {"publish": "google", "profile": "test-profile", "publish_dry_run": True},
        ]
        for fields in combos:
            with self.subTest(fields=fields), capture_stderr() as err:
                self.assertEqual(check_publish_args(_ns(**fields)), 0)
                self.assertEqual(err.getvalue(), "")


class TestPublishIfRequested(unittest.TestCase):
    def test_returns_zero_without_importing_drive_publish(self) -> None:
        # A None entry makes any import of drive.publish raise ImportError.
        with mock.patch.dict(sys.modules, {"drive.publish": None}):
            with capture_stdout() as out, capture_stderr() as err:
                rc = publish_if_requested("x.pptx", "slides", _ns())

        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")

    def test_delegates_to_publish_generated_when_requested(self) -> None:
        args = _ns(publish="google")

        with mock.patch("drive.publish.publish_generated", return_value=5) as pg:
            rc = publish_if_requested("x.pptx", "slides", args)

        self.assertEqual(rc, 5)
        pg.assert_called_once_with("x.pptx", "slides", args)


class TestTransportErrors(unittest.TestCase):
    def test_includes_httplib2_error_when_available(self) -> None:
        try:
            import httplib2
        except ImportError:
            self.skipTest("httplib2 not installed")
        self.assertIn(httplib2.HttpLib2Error, _transport_errors())
        self.assertEqual(_transport_errors()[0], OSError)

    def test_falls_back_to_oserror_when_optional_libs_missing(self) -> None:
        with mock.patch.dict(sys.modules, {"httplib2": None, "google.auth.exceptions": None}):
            self.assertEqual(_transport_errors(), (OSError,))

    def test_includes_google_auth_transport_error_when_available(self) -> None:
        try:
            from google.auth.exceptions import TransportError
        except ImportError:
            self.skipTest("google-auth not installed")
        self.assertIn(TransportError, _transport_errors())

    def test_google_auth_missing_keeps_httplib2(self) -> None:
        try:
            import httplib2
        except ImportError:
            self.skipTest("httplib2 not installed")
        with mock.patch.dict(sys.modules, {"google.auth.exceptions": None}):
            self.assertEqual(_transport_errors(), (OSError, httplib2.HttpLib2Error))


class TestOpenClient(unittest.TestCase):
    def test_builds_client_from_resolved_profile_paths(self) -> None:
        service = FakeDriveService()
        with (
            mock.patch("drive.auth.resolve_paths", return_value="PATHS") as resolve,
            mock.patch("drive.auth.build_service", return_value=service) as build,
        ):
            client = open_client("test-profile")

        resolve.assert_called_once_with("test-profile")
        build.assert_called_once_with("PATHS")
        self.assertIsInstance(client, DriveClient)
        self.assertEqual(service.calls, [])

    def test_default_profile_is_none(self) -> None:
        with (
            mock.patch("drive.auth.resolve_paths", return_value="PATHS") as resolve,
            mock.patch("drive.auth.build_service", return_value=FakeDriveService()),
        ):
            open_client()

        resolve.assert_called_once_with(None)

    def test_auth_failure_propagates(self) -> None:
        with (
            mock.patch("drive.auth.resolve_paths", return_value="PATHS"),
            mock.patch("drive.auth.build_service", side_effect=AuthError("no token")),
            self.assertRaises(AuthError),
        ):
            open_client("test-profile")

    def test_drive_cli_open_client_delegates_with_args_profile(self) -> None:
        from drive.cli import _open_client

        sentinel = DriveClient(FakeDriveService())
        with mock.patch("drive.publish.open_client", return_value=sentinel) as opener:
            client = _open_client(argparse.Namespace(profile="test-profile"))

        opener.assert_called_once_with("test-profile")
        self.assertIs(client, sentinel)

    def test_drive_cli_open_client_propagates_auth_failure(self) -> None:
        from drive.cli import _open_client

        with (
            mock.patch("drive.auth.resolve_paths", return_value="PATHS"),
            mock.patch("drive.auth.build_service", side_effect=AuthError("no token")),
            self.assertRaises(AuthError),
        ):
            _open_client(argparse.Namespace(profile=None))


class TestRequireProfile(unittest.TestCase):
    def test_known_profile_passes(self) -> None:
        ini = {"drive.test-profile": {"credentials": "c.json", "token": "t.json"}}
        with mock.patch("core.constants.read_credential_ini_merged", return_value=ini):
            _require_profile("test-profile")

    def test_missing_section_raises_config_error_with_hint(self) -> None:
        with (
            mock.patch("core.constants.read_credential_ini_merged", return_value={}),
            self.assertRaises(ConfigError) as ctx,
        ):
            _require_profile("typo")

        self.assertIn("[drive.typo]", str(ctx.exception))
        self.assertTrue(ctx.exception.hint)

    def test_empty_section_raises_config_error(self) -> None:
        with (
            mock.patch(
                "core.constants.read_credential_ini_merged", return_value={"drive.typo": {}}
            ),
            self.assertRaises(ConfigError),
        ):
            _require_profile("typo")


class PublishTestCase(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeDriveService()
        self.client = DriveClient(self.fake, media_factory=_media)

    def make_file(self, name: str) -> str:
        path = Path(self.tmpdir) / name
        path.write_bytes(b"data")
        return str(path)


class TestPublishFile(PublishTestCase):
    def test_uploads_with_injected_client(self) -> None:
        path = self.make_file("deck.pptx")
        self.fake.responses["files.create"] = [drive_file("N1", "deck")]

        with mock.patch("drive.publish.open_client") as opener:
            result = publish_file(path, "slides", PublishOptions(publish="google"), self.client)

        opener.assert_not_called()
        self.assertEqual((result.action, result.file.id), ("created", "N1"))
        self.assertEqual([name for name, _ in self.fake.calls], ["files.create"])

    def test_passes_folder_and_update_id_through(self) -> None:
        path = self.make_file("deck.pptx")
        client = mock.Mock(spec=DriveClient)

        publish_file(path, None, PublishOptions(publish="google", folder_id="FOLD"), client)
        publish_file(path, None, PublishOptions(publish="google", update_file_id="ID1"), client)

        first, second = client.upload.call_args_list
        self.assertEqual(first, mock.call(path, "FOLD", None, update_file_id=None))
        self.assertEqual(second, mock.call(path, None, None, update_file_id="ID1"))

    def test_builds_client_with_profile_when_none_injected(self) -> None:
        path = self.make_file("deck.pptx")
        fake_client = mock.Mock(spec=DriveClient)

        with (
            mock.patch("drive.publish._require_profile") as require,
            mock.patch("drive.publish.open_client", return_value=fake_client) as opener,
        ):
            publish_file(path, None, PublishOptions(publish="google", profile="test-profile"))

        require.assert_called_once_with("test-profile")

        opener.assert_called_once_with("test-profile")
        fake_client.upload.assert_called_once()

    def test_unknown_profile_is_rejected_before_authenticating(self) -> None:
        path = self.make_file("deck.pptx")

        with (
            mock.patch("core.constants.read_credential_ini_merged", return_value={}),
            mock.patch("drive.publish.open_client") as opener,
            self.assertRaises(ConfigError),
        ):
            publish_file(path, None, PublishOptions(publish="google", profile="typo"))

        opener.assert_not_called()

    def test_no_profile_skips_profile_check(self) -> None:
        path = self.make_file("deck.pptx")

        with (
            mock.patch("core.constants.read_credential_ini_merged") as reader,
            mock.patch("drive.publish.open_client", return_value=mock.Mock(spec=DriveClient)),
        ):
            publish_file(path, None, PublishOptions(publish="google"))

        reader.assert_not_called()


class TestPublishGeneratedDryRun(PublishTestCase):
    def _dry(self, **fields: object) -> argparse.Namespace:
        return _ns(publish="google", publish_dry_run=True, **fields)

    def test_prints_plan_without_any_call(self) -> None:
        path = self.make_file("x.svg")

        with (
            mock.patch("drive.publish.open_client") as opener,
            capture_stdout() as out,
        ):
            rc = publish_generated(path, None, self._dry(), self.client)

        self.assertEqual(rc, 0)
        opener.assert_not_called()
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(
            out.getvalue().strip(),
            f"would-upload path={path} name=x.svg mime=image/svg+xml "
            "folder=(root) convert= overwrite=false",
        )

    def test_plan_reports_folder_and_conversion(self) -> None:
        path = self.make_file("deck.pptx")

        with capture_stdout() as out:
            publish_generated(path, "slides", self._dry(folder_id="FOLD"), self.client)

        line = out.getvalue().strip()
        self.assertIn("folder=FOLD", line)
        self.assertIn("convert=slides", line)
        self.assertIn("overwrite=false", line)
        self.assertNotIn("update=", line)
        self.assertEqual(self.fake.calls, [])

    def test_plan_appends_update_id(self) -> None:
        path = self.make_file("deck.pptx")

        with capture_stdout() as out:
            publish_generated(path, "slides", self._dry(update_file_id="ID1"), self.client)

        line = out.getvalue().strip()
        self.assertTrue(line.startswith("would-update "))
        self.assertTrue(line.endswith(" update=ID1"))
        self.assertIn("folder=(unchanged)", line)
        self.assertNotIn("overwrite=", line)
        self.assertNotIn("folder=(root)", line)
        self.assertEqual(self.fake.calls, [])

    def test_plan_rejects_mismatched_suffix(self) -> None:
        path = self.make_file("deck.pdf")

        with capture_stdout() as out, capture_stderr() as err:
            rc = publish_generated(path, "slides", self._dry(), self.client)

        self.assertEqual(rc, int(ExitCode.USAGE))
        self.assertEqual(out.getvalue(), "")
        self.assertIn(".pptx", err.getvalue())


class TestPublishGeneratedUpload(PublishTestCase):
    def test_created_report_line(self) -> None:
        path = self.make_file("x.png")
        self.fake.responses["files.create"] = [drive_file("N1", "x.png")]

        with capture_stdout() as out, capture_stderr() as err:
            rc = publish_generated(path, None, _ns(publish="google"), self.client)

        self.assertEqual(rc, 0)
        self.assertEqual(
            out.getvalue().strip(), "Published: created N1 https://drive.example/view/N1"
        )
        self.assertEqual(err.getvalue(), "")
        create = self.fake.calls_to("files.create")
        self.assertEqual(len(create), 1)
        self.assertNotIn("mimeType", create[0]["body"])

    def test_updated_report_line(self) -> None:
        path = self.make_file("deck.pptx")
        self.fake.responses["files.get"] = [
            drive_file("ID1", "deck", mimeType="application/vnd.google-apps.presentation")
        ]
        self.fake.responses["files.update"] = [drive_file("ID1", "deck")]
        args = _ns(publish="google", update_file_id="ID1")

        with capture_stdout() as out:
            rc = publish_generated(path, "slides", args, self.client)

        self.assertEqual(rc, 0)
        self.assertEqual(
            out.getvalue().strip(), "Published: updated ID1 https://drive.example/view/ID1"
        )
        self.assertEqual([n for n, _ in self.fake.calls], ["files.get", "files.update"])

    def test_cli_error_codes_are_preserved(self) -> None:
        path = self.make_file("x.png")
        cases = [
            (DriveError("bad flags", ExitCode.USAGE), 2),
            (AuthError("no token"), 4),
            (NotFoundError("gone"), 6),
        ]
        for exc, code in cases:
            with self.subTest(code=code):
                client = mock.Mock(spec=DriveClient)
                client.upload.side_effect = exc
                with capture_stdout() as out, capture_stderr() as err:
                    rc = publish_generated(path, None, _ns(publish="google"), client)
                self.assertEqual(rc, code)
                self.assertEqual(err.getvalue().strip(), f"Error publishing: {exc}")
                self.assertEqual(out.getvalue(), "")

    def test_mismatched_suffix_is_rejected_before_upload(self) -> None:
        cases = [("deck.pdf", "slides", ".pptx"), ("book.csv", "sheets", ".xlsx")]
        for name, convert, expected in cases:
            with self.subTest(name=name):
                path = self.make_file(name)
                args = _ns(publish="google", update_file_id="PDF_ID")
                with capture_stdout() as out, capture_stderr() as err:
                    rc = publish_generated(path, convert, args, self.client)
                self.assertEqual(rc, int(ExitCode.USAGE))
                self.assertIn(f"needs a {expected} file", err.getvalue())
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(self.fake.calls, [])

    def test_matching_suffix_is_case_insensitive_and_uploads(self) -> None:
        path = self.make_file("DECK.PPTX")
        self.fake.responses["files.create"] = [drive_file("N1", "DECK")]

        with capture_stdout():
            rc = publish_generated(path, "slides", _ns(publish="google"), self.client)

        self.assertEqual(rc, 0)

    def test_hint_is_printed_to_stderr(self) -> None:
        path = self.make_file("x.png")
        client = mock.Mock(spec=DriveClient)
        client.upload.side_effect = AuthError("no token", hint="re-run consent")

        with capture_stderr() as err:
            rc = publish_generated(path, None, _ns(publish="google"), client)

        self.assertEqual(rc, 4)
        self.assertEqual(
            err.getvalue().splitlines(), ["Error publishing: no token", "Hint: re-run consent"]
        )

    def test_google_transport_error_from_open_client_returns_network_error(self) -> None:
        try:
            from google.auth.exceptions import TransportError
        except ImportError:
            self.skipTest("google-auth not installed")
        path = self.make_file("x.png")

        with (
            mock.patch("drive.auth.resolve_paths", return_value="PATHS"),
            mock.patch("drive.auth.build_service", side_effect=TransportError("refresh failed")),
            capture_stderr() as err,
        ):
            rc = publish_generated(path, None, _ns(publish="google"))

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertIn("Error publishing: refresh failed", err.getvalue())

    def test_generic_drive_error_maps_to_network_error(self) -> None:
        path = self.make_file("x.png")
        client = mock.Mock(spec=DriveClient)
        client.upload.side_effect = DriveError("upload 'x.png' failed: boom")

        with capture_stderr() as err:
            rc = publish_generated(path, None, _ns(publish="google"), client)

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertIn("Error publishing: upload 'x.png' failed: boom", err.getvalue())

    def test_oserror_from_service_is_reported_not_raised(self) -> None:
        path = self.make_file("x.png")
        self.fake.responses["files.create"] = [OSError("connection reset")]

        with capture_stdout() as out, capture_stderr() as err:
            rc = publish_generated(path, None, _ns(publish="google"), self.client)

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertEqual(err.getvalue().strip(), "Error publishing: connection reset")
        self.assertNotIn("Traceback", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_httplib2_error_is_reported_not_raised(self) -> None:
        try:
            import httplib2
        except ImportError:
            self.skipTest("httplib2 not installed")
        path = self.make_file("x.png")
        self.fake.responses["files.create"] = [httplib2.HttpLib2Error("dns failure")]

        with capture_stderr() as err:
            rc = publish_generated(path, None, _ns(publish="google"), self.client)

        self.assertEqual(rc, int(ExitCode.NETWORK_ERROR))
        self.assertIn("Error publishing: dns failure", err.getvalue())

    def test_unrelated_exception_is_not_swallowed(self) -> None:
        path = self.make_file("x.png")
        self.fake.responses["files.create"] = [ValueError("programming bug")]

        with self.assertRaises(ValueError):
            publish_generated(path, None, _ns(publish="google"), self.client)

    def test_missing_generated_file_is_not_found(self) -> None:
        missing = str(Path(self.tmpdir) / "absent.png")

        with capture_stderr() as err:
            rc = publish_generated(missing, None, _ns(publish="google"), self.client)

        self.assertEqual(rc, int(ExitCode.NOT_FOUND))
        self.assertIn("Error publishing:", err.getvalue())
        self.assertEqual(self.fake.calls, [])


if __name__ == "__main__":
    unittest.main()
