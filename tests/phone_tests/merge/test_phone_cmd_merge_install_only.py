"""Tests for phone CLI reorg install-only mode.

Covers cmd_reorg --install-only. All subprocess/cfgutil interactions are
mocked: no real device or network is required.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.phone_tests.cli.fixtures import make_args
from tests.phone_tests.merge.phone_cmd_merge_helpers import _CFG_625, _cfg_result, _chdir


class TestReorgInstallOnly(unittest.TestCase):
    """reorg --install-only: skip export/merge/build, install an existing profile."""

    def test_install_only_success_with_625(self):
        """--install-only with existing profile + cfgutil 625 → rc 0, no export/merge/build."""
        from phone.cli.cmd_merge import cmd_reorg

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            (dp / "out").mkdir()
            profile = dp / "out" / "ios.merged.mobileconfig"
            profile.write_bytes(b"fake-profile")

            with (
                _chdir(dp),
                patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
                patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
                patch(
                    "phone.cli.cmd_merge.subprocess.run",
                    return_value=_cfg_result(1, stderr=_CFG_625),
                ) as run,
            ):
                args = make_args(
                    device_label="bcsphone",
                    udid="UDID-X",
                    install_only=True,
                    no_install=False,
                    dry_run=False,
                    profile_path=str(profile),
                    out=None,
                    keep="",
                )
                rc = cmd_reorg(args)

        self.assertEqual(rc, 0)
        # subprocess.run must have been called once (cfgutil install-profile only)
        run.assert_called_once()
        call_cmd = run.call_args[0][0]
        self.assertIn("install-profile", call_cmd)
        # export-device must NOT have been called
        self.assertNotIn("export-device", call_cmd)

    def test_install_only_profile_not_found(self):
        """--install-only with nonexistent profile → nonzero, no cfgutil call."""
        from phone.cli.cmd_merge import cmd_reorg

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            (dp / "out").mkdir()
            with _chdir(dp), patch("phone.cli.cmd_merge.subprocess.run") as run:
                args = make_args(
                    device_label="bcsphone",
                    udid="UDID-X",
                    install_only=True,
                    no_install=False,
                    dry_run=False,
                    profile_path=str(dp / "out" / "nonexistent.mobileconfig"),
                    out=None,
                    keep="",
                )
                rc = cmd_reorg(args)

        self.assertNotEqual(rc, 0)
        run.assert_not_called()

    def test_install_only_and_no_install_are_mutually_exclusive(self):
        """--install-only + --no-install → error, nonzero."""
        from phone.cli.cmd_merge import cmd_reorg

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            with _chdir(dp), patch("phone.cli.cmd_merge.subprocess.run") as run:
                args = make_args(
                    device_label="bcsphone",
                    udid="UDID-X",
                    install_only=True,
                    no_install=True,
                    dry_run=False,
                    profile_path=None,
                    out=None,
                    keep="",
                )
                rc = cmd_reorg(args)

        self.assertNotEqual(rc, 0)
        run.assert_not_called()

    def test_install_only_dry_run_no_subprocess(self):
        """--install-only --dry-run → prints, rc 0, no subprocess.run."""
        from phone.cli.cmd_merge import cmd_reorg

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            (dp / "out").mkdir()
            profile = dp / "out" / "ios.merged.mobileconfig"
            profile.write_bytes(b"fake-profile")

            with _chdir(dp), patch("phone.cli.cmd_merge.subprocess.run") as run:
                args = make_args(
                    device_label="bcsphone",
                    udid="UDID-X",
                    install_only=True,
                    no_install=False,
                    dry_run=True,
                    profile_path=str(profile),
                    out=None,
                    keep="",
                )
                rc = cmd_reorg(args)

        self.assertEqual(rc, 0)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
