"""Tests for phone CLI device label / UDID / ECID resolution helpers.

Covers _udid_for_label, the default device label and _resolve_reorg_udid.
All subprocess/cfgutil interactions are mocked: no real device or network is
required.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.phone_tests.cli.fixtures import make_args


class TestUdidForLabel(unittest.TestCase):
    """_udid_for_label: resolve device label → UDID from credentials.ini."""

    def _write_creds(self, dir_path: Path) -> Path:
        p = dir_path / "credentials.ini"
        p.write_text("[ios_devices]\nbcsphone = 00008150-ABCDEF\n")
        return p

    def test_known_label_resolves(self):
        from phone.cli.cmd_merge import _udid_for_label

        with tempfile.TemporaryDirectory() as d:
            creds = self._write_creds(Path(d))
            with patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds)}):
                self.assertEqual(_udid_for_label("bcsphone"), "00008150-ABCDEF")

    def test_unknown_label_returns_none(self):
        from phone.cli.cmd_merge import _udid_for_label

        with tempfile.TemporaryDirectory() as d:
            creds = self._write_creds(Path(d))
            with patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds)}):
                self.assertIsNone(_udid_for_label("nope"))

    def test_missing_file_returns_none(self):
        from phone.cli.cmd_merge import _udid_for_label

        with patch.dict(os.environ, {"IOS_CREDS_FILE": "/nonexistent/creds.ini"}):
            # Also ensure the ~/.config fallback doesn't accidentally match.
            self.assertIn(_udid_for_label("zzz-unlikely-label"), (None,))


class TestDefaultDeviceLabel(unittest.TestCase):
    """Configurable default device label ([ios_devices] default = <label>)."""

    def _creds(self, dir_path: Path, body: str) -> Path:
        p = dir_path / "credentials.ini"
        p.write_text(body)
        return p

    def test_default_label_read_from_config(self):
        from phone.cli import cmd_merge

        with tempfile.TemporaryDirectory() as d:
            creds = self._creds(
                Path(d), "[ios_devices]\ndefault = bcsphone\nbcsphone = 00008150-X\n"
            )
            with (
                patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds)}),
                patch("core.constants.credential_ini_paths", return_value=[str(creds)]),
            ):
                self.assertEqual(cmd_merge._default_device_label(), "bcsphone")

    def test_no_default_returns_none(self):
        from phone.cli import cmd_merge

        with tempfile.TemporaryDirectory() as d:
            creds = self._creds(Path(d), "[ios_devices]\nbcsphone = 00008150-X\n")
            with (
                patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds)}),
                patch("core.constants.credential_ini_paths", return_value=[str(creds)]),
            ):
                self.assertIsNone(cmd_merge._default_device_label())

    def test_reorg_uses_configured_default_when_no_flag(self):
        from phone.cli.cmd_merge import _resolve_reorg_udid

        with tempfile.TemporaryDirectory() as d:
            creds = self._creds(
                Path(d), "[ios_devices]\ndefault = bcsphone\nbcsphone = 00008150-X\n"
            )
            args = make_args(udid=None, device_label=None)
            with (
                patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds), "IOS_DEVICE_UDID": ""}),
                patch("core.constants.credential_ini_paths", return_value=[str(creds)]),
            ):
                udid, rc = _resolve_reorg_udid(args, dry_run=False)
            self.assertEqual(rc, 0)
            self.assertEqual(udid, "00008150-X")

    def test_reorg_no_default_falls_back_to_autodetect(self):
        """No flag + no configured default → empty udid (cfgutil auto-detects), rc 0."""
        from phone.cli.cmd_merge import _resolve_reorg_udid

        with tempfile.TemporaryDirectory() as d:
            creds = self._creds(Path(d), "[ios_devices]\nfoo = ABC\n")
            args = make_args(udid=None, device_label=None)
            with (
                patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds), "IOS_DEVICE_UDID": ""}),
                patch("core.constants.credential_ini_paths", return_value=[str(creds)]),
            ):
                udid, rc = _resolve_reorg_udid(args, dry_run=False)
            self.assertEqual(rc, 0)
            self.assertEqual(udid, "")

    def test_reorg_broken_default_fails_fast(self):
        """A CONFIGURED default label that has no UDID entry fails fast (not dry-run)."""
        from phone.cli.cmd_merge import _resolve_reorg_udid

        with tempfile.TemporaryDirectory() as d:
            creds = self._creds(Path(d), "[ios_devices]\ndefault = ghost\nbcsphone = 00008150-X\n")
            args = make_args(udid=None, device_label=None)
            with (
                patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds), "IOS_DEVICE_UDID": ""}),
                patch("core.constants.credential_ini_paths", return_value=[str(creds)]),
            ):
                _, rc = _resolve_reorg_udid(args, dry_run=False)
            self.assertEqual(rc, 1)

    def test_reorg_broken_default_dry_run_is_lenient(self):
        """Under --dry-run, a broken configured default does not error."""
        from phone.cli.cmd_merge import _resolve_reorg_udid

        with tempfile.TemporaryDirectory() as d:
            creds = self._creds(Path(d), "[ios_devices]\ndefault = ghost\nbcsphone = 00008150-X\n")
            args = make_args(udid=None, device_label=None)
            with (
                patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds), "IOS_DEVICE_UDID": ""}),
                patch("core.constants.credential_ini_paths", return_value=[str(creds)]),
            ):
                udid, rc = _resolve_reorg_udid(args, dry_run=True)
            self.assertEqual(rc, 0)
            self.assertEqual(udid, "")

    def test_reorg_explicit_unknown_label_fails_fast(self):
        """An EXPLICIT unresolvable label errors, even when a default exists."""
        from phone.cli.cmd_merge import _resolve_reorg_udid

        with tempfile.TemporaryDirectory() as d:
            creds = self._creds(
                Path(d), "[ios_devices]\ndefault = bcsphone\nbcsphone = 00008150-X\n"
            )
            args = make_args(udid=None, device_label="no-such-device")
            with (
                patch.dict(os.environ, {"IOS_CREDS_FILE": str(creds), "IOS_DEVICE_UDID": ""}),
                patch("core.constants.credential_ini_paths", return_value=[str(creds)]),
            ):
                _, rc = _resolve_reorg_udid(args, dry_run=False)
            self.assertEqual(rc, 1)


class TestResolveEcid(unittest.TestCase):
    """map_udid_to_ecid: parse cfgutil list output for a UDID's ECID."""

    def test_matches_udid_line(self):
        from phone.device import map_udid_to_ecid

        listing = (
            "Type: iPhone18,2\tECID: 0x578D421D8401C\t"
            "UDID: 00008150-000578D421D8401C Name: Brian Phone\n"
        )
        with patch("phone.device.subprocess.check_output", return_value=listing):
            ecid = map_udid_to_ecid("/usr/bin/cfgutil", "00008150-000578D421D8401C")

        self.assertEqual(ecid, "0x578D421D8401C")

    def test_absent_udid_returns_empty(self):
        from phone.device import map_udid_to_ecid

        with patch(
            "phone.device.subprocess.check_output",
            return_value="Type: iPhone\tECID: 0xAAA\tUDID: other\n",
        ):
            ecid = map_udid_to_ecid("/usr/bin/cfgutil", "00008150-NOTHERE")

        self.assertEqual(ecid, "")


if __name__ == "__main__":
    unittest.main()
