"""Tests for phone CLI merge-folders and the reorg install step.

Covers cmd_merge_folders and _reorg_install. All subprocess/cfgutil
interactions are mocked: no real device or network is required. The 625
copy-then-tap success path (the macOS-26 install contract) is the key case.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from tests.phone_tests.cli.fixtures import make_args
from tests.phone_tests.merge.phone_cmd_merge_helpers import _CFG_625, _cfg_result, _write_layout


class TestCmdMergeFolders(unittest.TestCase):
    """cmd_merge_folders: plan generation, conservation, error paths."""

    def test_writes_plan_and_returns_zero(self):
        from phone.cli.cmd_merge import cmd_merge_folders

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            layout = _write_layout(dp)
            plan_out = dp / "plan.yaml"
            args = make_args(layout=str(layout), plan=str(plan_out), keep="", dump_folder_names="")

            rc = cmd_merge_folders(args)

            self.assertEqual(rc, 0)
            self.assertTrue(plan_out.exists())
            plan = yaml.safe_load(plan_out.read_text())
            # Other dump folder eliminated; its apps redistributed.
            self.assertNotIn("Other", plan["folders"])

    def test_missing_layout_returns_two(self):
        from phone.cli.cmd_merge import cmd_merge_folders

        with tempfile.TemporaryDirectory() as d:
            args = make_args(
                layout=str(Path(d) / "nonexistent.yaml"),
                plan=str(Path(d) / "should-not-write.yaml"),
                keep="",
                dump_folder_names="",
            )

            rc = cmd_merge_folders(args)

        self.assertEqual(rc, 2)

    def test_conservation_failure_returns_one(self):
        from phone.cli.cmd_merge import cmd_merge_folders

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            layout = _write_layout(dp)
            plan_out = dp / "plan.yaml"
            args = make_args(layout=str(layout), plan=str(plan_out), keep="", dump_folder_names="")

            # Force a plan that drops an app so verify_conservation raises.
            bad_plan = MagicMock()
            bad_plan.to_dict.return_value = {"dock": [], "pins": [], "folders": {}}
            bad_plan.folders = {}
            with patch("phone.cli.cmd_merge.merge_folders", return_value=bad_plan):
                rc = cmd_merge_folders(args)

            self.assertEqual(rc, 1)

    def test_keep_and_dump_args_parsed(self):
        from phone.cli.cmd_merge import cmd_merge_folders

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            layout = _write_layout(dp)
            plan_out = dp / "plan.yaml"
            args = make_args(
                layout=str(layout),
                plan=str(plan_out),
                keep="com.apple.mobilesafari, com.apple.Preferences",
                dump_folder_names="Other",
            )

            captured = {}
            real = __import__("phone.layout_merge", fromlist=["merge_folders"]).merge_folders

            def spy(layout_arg, keep=None, dump_folders=None):
                captured["keep"] = keep
                captured["dump_folders"] = dump_folders
                return real(layout_arg, keep=keep, dump_folders=dump_folders)

            with patch("phone.cli.cmd_merge.merge_folders", side_effect=spy):
                rc = cmd_merge_folders(args)

            self.assertEqual(rc, 0)
            self.assertEqual(captured["keep"], ["com.apple.mobilesafari", "com.apple.Preferences"])
            self.assertEqual(captured["dump_folders"], ["Other"])


class TestReorgInstall625(unittest.TestCase):
    """_reorg_install: the macOS-26 copy-then-tap (625) contract."""

    def test_625_message_is_success(self):
        """cfgutil exits 1 with the 625 phrase → treated as SUCCESS (rc 0)."""
        from phone.cli.cmd_merge import _reorg_install

        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(1, stderr=_CFG_625),
            ),
        ):
            rc = _reorg_install(
                dry_run=False,
                no_install=False,
                out_profile=Path("out/x.mobileconfig"),
                udid="",
            )

        self.assertEqual(rc, 0)

    def test_625_success_suppresses_raw_cfgutil_error(self):
        """On the 625 success path, cfgutil's raw 'error:' line is NOT printed."""
        import contextlib
        import io

        from phone.cli.cmd_merge import _reorg_install

        out, err = io.StringIO(), io.StringIO()
        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(1, stderr=_CFG_625),
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertEqual(rc, 0)
        combined = out.getvalue() + err.getvalue()
        self.assertNotIn("cfgutil: error:", combined)
        self.assertIn("Profile copied to device", out.getvalue())

    def test_clean_success_rc0(self):
        from phone.cli.cmd_merge import _reorg_install

        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(0, stdout="ok"),
            ),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertEqual(rc, 0)

    def test_device_locked_is_failure(self):
        """A genuine error (4009, no 625 phrase) must NOT be a success."""
        from phone.cli.cmd_merge import _reorg_install

        locked = (
            "cfgutil: error: The device is locked.\n"
            "(Domain: MCInstallationErrorDomain Code: 4009)\n"
        )
        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(1, stderr=locked),
            ),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertNotEqual(rc, 0)

    def test_failure_prints_output_tail_and_hints(self):
        """Failure surfaces cfgutil's output tail and hedged cause hints."""
        import contextlib
        import io

        from phone.cli.cmd_merge import _reorg_install

        out = '"install-profile" failed on <device>\n'
        err = io.StringIO()
        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(1, stdout=out),
            ),
            contextlib.redirect_stderr(err),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        text = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn('"install-profile" failed on <device>', text)
        self.assertIn("rc=1", text)
        self.assertIn("locked or asleep", text)
        self.assertIn("VPN & Device Management", text)
        self.assertIn("not detected", text)

    def test_failure_with_empty_output_still_hints(self):
        import contextlib
        import io

        from phone.cli.cmd_merge import _reorg_install

        err = io.StringIO()
        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch("phone.cli.cmd_merge.subprocess.run", return_value=_cfg_result(1)),
            contextlib.redirect_stderr(err),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertEqual(rc, 1)
        self.assertIn("(none)", err.getvalue())
        self.assertIn("locked or asleep", err.getvalue())

    def test_625_success_prints_no_hints(self):
        import contextlib
        import io

        from phone.cli.cmd_merge import _reorg_install

        err = io.StringIO()
        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(1, stderr=_CFG_625),
            ),
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertEqual(rc, 0)
        self.assertNotIn("Possible causes", err.getvalue())

    def test_no_devices_is_failure(self):
        from phone.cli.cmd_merge import _reorg_install

        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(1, stderr="cfgutil: error: no devices found"),
            ),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertNotEqual(rc, 0)

    def test_bare_625_substring_not_success(self):
        """Output containing '625' but not the cfgutil phrase is NOT success."""
        from phone.cli.cmd_merge import _reorg_install

        with (
            patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            patch("phone.cli.cmd_merge.map_udid_to_ecid", return_value=None),
            patch(
                "phone.cli.cmd_merge.subprocess.run",
                return_value=_cfg_result(1, stdout="installed 625 profiles earlier"),
            ),
        ):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertNotEqual(rc, 0)

    def test_no_cfgutil_returns_error(self):
        from phone.cli.cmd_merge import _reorg_install

        with patch("phone.cli.cmd_merge.find_cfgutil_path", side_effect=FileNotFoundError):
            rc = _reorg_install(False, False, Path("out/x.mobileconfig"), "")

        self.assertNotEqual(rc, 0)

    def test_no_install_skips_cfgutil(self):
        from phone.cli.cmd_merge import _reorg_install

        with patch("phone.cli.cmd_merge.subprocess.run") as run:
            rc = _reorg_install(
                dry_run=False,
                no_install=True,
                out_profile=Path("out/x.mobileconfig"),
                udid="",
            )

        self.assertEqual(rc, 0)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
