"""Tests for Gmail client wiring, the CLI command, and ICS draft sad paths.

Tests for the ICS draft consumer pipeline.

Covers:
- One-off event with datetime (DTSTART/DTEND with time)
- All-day event (VALUE=DATE)
- Weekly recurring event with RRULE (BYDAY, INTERVAL)
- Default path creates a DRAFT and never sends
- dry-run does not call create_draft_raw
- ICS content is asserted, not just presence"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from calendars.outlook_pipelines.ics_draft import IcsDraftProcessor, IcsDraftRequest
from tests.calendars_tests.ics_draft_helpers import (
    _fake_gmail_client,
)
from tests.fixtures import write_yaml


class TestGmailClientWiring(unittest.TestCase):
    """The non-dry-run path must build a client that can actually create a draft.

    Regression test: run_outlook_ics_draft originally used
    build_gmail_service_from_args, which returns calendars.gmail_service.GmailService
    — a read-only scan wrapper with no create_draft_raw. The command therefore
    raised AttributeError on every real run while passing every --dry-run test,
    because dry-run never touches the client.
    """

    def test_gmail_service_lacks_create_draft_raw(self):
        """Pin the reason the old wiring was wrong, so it cannot silently return."""
        from calendars.gmail_service import GmailService

        self.assertFalse(
            hasattr(GmailService, "create_draft_raw"),
            "If GmailService gains create_draft_raw, revisit run_outlook_ics_draft",
        )

    def test_non_dry_run_without_client_fails_loudly(self):
        """dry_run=False with no client raises rather than silently doing nothing.

        This is the other half of the wiring bug: if the client fails to build,
        the run must stop, not produce a success envelope having created no draft.
        """
        request = IcsDraftRequest(
            config_path="plan.yaml",
            recipient="a@b.com",
            subject="S",
            dry_run=False,
            gmail_client=None,
        )
        proc = IcsDraftProcessor()
        with patch.object(
            proc,
            "_load_events",
            return_value=[
                {"subject": "X", "start": "2026-05-01T09:00:00", "end": "2026-05-01T10:00:00"}
            ],
        ):
            with self.assertRaises(ValueError) as ctx:
                proc._process_safe(request)
        self.assertIn("gmail_client is required", str(ctx.exception))

    def test_non_dry_run_builds_a_draft_capable_client(self):
        """The client handed to the processor must expose create_draft_raw."""
        import argparse

        from calendars.outlook import commands

        captured = {}

        def _capture(request, _proc, _prod):
            captured["client"] = request.gmail_client
            return 0

        args = argparse.Namespace(
            config="plan.yaml",
            recipient="a@b.com",
            subject="S",
            dry_run=False,
            profile=None,
            credentials=None,
            token=None,
            cache=None,
        )
        fake_client = MagicMock()
        with (
            patch("mail.gmail_api.GmailClient", return_value=fake_client),
            patch("core.auth.resolve_gmail_credentials", return_value=("c.json", "t.json")),
            patch.object(commands, "run_pipeline", side_effect=_capture),
        ):
            rc = commands.run_outlook_ics_draft(args)

        self.assertEqual(rc, 0)
        self.assertIs(captured["client"], fake_client)
        fake_client.authenticate.assert_called_once()

    def test_dry_run_builds_no_client_at_all(self):
        """--dry-run must not construct or authenticate any Gmail client."""
        import argparse

        from calendars.outlook import commands

        captured = {}

        def _capture(request, _proc, _prod):
            captured["client"] = request.gmail_client
            return 0

        args = argparse.Namespace(
            config="plan.yaml",
            recipient="a@b.com",
            subject="S",
            dry_run=True,
            profile=None,
            credentials=None,
            token=None,
            cache=None,
        )
        with (
            patch("mail.gmail_api.GmailClient") as client_cls,
            patch.object(commands, "run_pipeline", side_effect=_capture),
        ):
            commands.run_outlook_ics_draft(args)

        self.assertIsNone(captured["client"])
        client_cls.assert_not_called()


class TestGmailServiceFromArgs(unittest.TestCase):
    """GmailService.from_args() wraps whatever the provider factory returns.

    Regression coverage for the read-only scan wrapper alongside
    TestGmailClientWiring above: from_args is what CLI parsers actually call
    to build a GmailService, but nothing previously drove it directly.
    """

    def test_from_args_wraps_provider_from_factory(self):
        """Success path: the built service wraps the exact provider returned."""
        import argparse

        from calendars.gmail_service import GmailService

        sentinel_provider = object()
        args = argparse.Namespace(profile="mail.gmail_personal")
        with patch(
            "mail.utils.cli_helpers.gmail_provider_from_args",
            return_value=sentinel_provider,
        ):
            service = GmailService.from_args(args)

        self.assertIsInstance(service, GmailService)
        self.assertIs(service.provider, sentinel_provider)

    def test_from_args_propagates_provider_factory_error(self):
        """Failure path: an error building the provider is not swallowed."""
        import argparse

        from calendars.gmail_service import GmailService

        args = argparse.Namespace(profile="missing.profile")
        with patch(
            "mail.utils.cli_helpers.gmail_provider_from_args",
            side_effect=RuntimeError("no credentials profile"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                GmailService.from_args(args)

        self.assertIn("no credentials profile", str(ctx.exception))


class TestCLIIcsDraftCommand(unittest.TestCase):
    """`outlook ics-draft` is reachable through the real parser with correct dests."""

    def test_ics_draft_command_registered(self):
        from calendars.cli.main import app

        parser = app.build_parser()
        args = parser.parse_args(
            ["outlook", "ics-draft", "--config", "plan.yaml", "--recipient", "a@b.com"]
        )
        self.assertEqual(args.config, "plan.yaml")
        self.assertEqual(args.recipient, "a@b.com")
        self.assertEqual(args.subject, "Calendar Plan")
        self.assertFalse(args.dry_run)

    def test_ics_draft_requires_config_and_recipient(self):
        """Both --config and --recipient are required; omitting them exits non-zero."""
        from calendars.cli.main import app

        parser = app.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["outlook", "ics-draft"])


class TestIcsDraftProcessSadPaths(unittest.TestCase):
    """process() converts failures into error envelopes instead of raising."""

    _EVENT = {"subject": "X", "start": "2026-05-01T09:00:00", "end": "2026-05-01T10:00:00"}

    def _request(self, dry_run=False, gmail_client=None) -> IcsDraftRequest:
        return IcsDraftRequest(
            config_path=Path("plan.yaml"),
            recipient="a@b.com",
            subject="S",
            dry_run=dry_run,
            gmail_client=gmail_client,
        )

    def test_process_config_without_events_returns_error_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            written = write_yaml({"other": []}, dir=tmp, filename="plan.yaml")
            req = self._request(dry_run=True)
            req.config_path = Path(written)
            env = IcsDraftProcessor().process(req)

        self.assertFalse(env.ok())
        self.assertEqual(env.diagnostics["message"], "Config must contain events: [] list")

    def test_process_non_dry_run_without_client_returns_error_envelope(self):
        proc = IcsDraftProcessor()
        with patch.object(proc, "_load_events", return_value=[self._EVENT]):
            env = proc.process(self._request(dry_run=False, gmail_client=None))

        self.assertFalse(env.ok())
        self.assertEqual(env.diagnostics["message"], "gmail_client is required when dry_run=False")

    def test_process_draft_creation_failure_returns_error_envelope(self):
        gmail = _fake_gmail_client()
        gmail.create_draft_raw.side_effect = RuntimeError("quota exceeded")
        proc = IcsDraftProcessor()
        with patch.object(proc, "_load_events", return_value=[self._EVENT]):
            env = proc.process(self._request(gmail_client=gmail))

        self.assertFalse(env.ok())
        self.assertEqual(env.diagnostics["message"], "quota exceeded")
        gmail.create_draft_raw.assert_called_once()

    def test_process_skips_non_dict_events(self):
        proc = IcsDraftProcessor()
        with (
            patch.object(proc, "_load_events", return_value=["junk", 42, self._EVENT]),
            redirect_stdout(io.StringIO()),
        ):
            env = proc.process(self._request(dry_run=True))

        self.assertTrue(env.ok(), env.diagnostics)
        self.assertEqual(env.payload.event_count, 1)
        self.assertEqual(env.payload.ics_payload.count("BEGIN:VEVENT"), 1)

    def test_process_empty_events_list_yields_zero_events(self):
        proc = IcsDraftProcessor()
        with patch.object(proc, "_load_events", return_value=[]), redirect_stdout(io.StringIO()):
            env = proc.process(self._request(dry_run=True))

        self.assertTrue(env.ok(), env.diagnostics)
        self.assertEqual(env.payload.event_count, 0)
        self.assertNotIn("BEGIN:VEVENT", env.payload.ics_payload)


class TestRunOutlookIcsDraftSadPaths(unittest.TestCase):
    """run_outlook_ics_draft returns non-zero on client or config failures."""

    def _args(self, config="plan.yaml", dry_run=False):
        import argparse

        return argparse.Namespace(
            config=config,
            recipient="a@b.com",
            subject="S",
            dry_run=dry_run,
            profile=None,
            credentials=None,
            token=None,
            cache=None,
        )

    def test_credential_resolution_failure_returns_one_without_running_pipeline(self):
        from calendars.outlook import commands

        buf = io.StringIO()
        with (
            patch("core.auth.resolve_gmail_credentials", side_effect=RuntimeError("no profile")),
            patch.object(commands, "run_pipeline") as pipeline,
            redirect_stdout(buf),
        ):
            rc = commands.run_outlook_ics_draft(self._args())

        self.assertEqual(rc, 1)
        self.assertIn("Failed to build Gmail client: no profile", buf.getvalue())
        pipeline.assert_not_called()

    def test_authentication_failure_returns_one_without_running_pipeline(self):
        from calendars.outlook import commands

        fake_client = MagicMock()
        fake_client.authenticate.side_effect = RuntimeError("token expired")
        buf = io.StringIO()
        with (
            patch("mail.gmail_api.GmailClient", return_value=fake_client),
            patch("core.auth.resolve_gmail_credentials", return_value=("c.json", "t.json")),
            patch.object(commands, "run_pipeline") as pipeline,
            redirect_stdout(buf),
        ):
            rc = commands.run_outlook_ics_draft(self._args())

        self.assertEqual(rc, 1)
        self.assertIn("token expired", buf.getvalue())
        pipeline.assert_not_called()

    def test_invalid_plan_config_returns_nonzero_exit(self):
        from calendars.outlook import commands

        with tempfile.TemporaryDirectory() as tmp:
            written = write_yaml({"other": []}, dir=tmp, filename="plan.yaml")
            with redirect_stdout(io.StringIO()), patch("sys.stderr", new=io.StringIO()):
                rc = commands.run_outlook_ics_draft(self._args(config=written, dry_run=True))

        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
