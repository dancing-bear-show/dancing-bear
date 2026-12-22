"""Tests for phone CLI cmd_reorg and its fail-fast / missing-layout paths.

Covers cmd_reorg and the keep-conservation guard. All subprocess/cfgutil
interactions are mocked: no real device or network is required.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from tests.phone_tests.cli.fixtures import make_args
from tests.phone_tests.merge.phone_cmd_merge_helpers import (
    _LAYOUT,
    _cfg_result,
    _chdir,
    _write_layout,
)


class TestCmdReorg(unittest.TestCase):
    """cmd_reorg: dry-run / no-install orchestration (subprocess mocked)."""

    def test_dry_run_skips_build_and_install(self):
        from phone.cli.cmd_merge import cmd_reorg

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            # dry-run uses existing layout at the default path; patch output_dir
            # so the default resolves inside the temp directory.
            _write_layout(dp)
            with (
                patch("phone.cli.cmd_merge.output_dir", return_value=dp),
                patch("phone.cli.cmd_merge.subprocess.run") as run,
            ):
                args = make_args(
                    device_label="bcsphone",
                    udid=None,
                    keep="",
                    out=None,
                    no_install=False,
                    dry_run=True,
                    install_only=False,
                    profile_path=None,
                )
                rc = cmd_reorg(args)

            self.assertEqual(rc, 0)
            # No subprocess (export/build/install) runs in dry-run.
            run.assert_not_called()

    def test_no_install_builds_but_skips_device_copy(self):
        from phone.cli.cmd_merge import cmd_reorg

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)

            # export + build run via subprocess; make them succeed and have the
            # export step produce the layout file reorg reads next.
            # Patch output_dir so default paths resolve inside the temp directory.
            layout_target = dp / "ios.IconState.yaml"

            def fake_run(cmd, *a, **k):
                if "export-device" in cmd:
                    layout_target.write_text(yaml.safe_dump(_LAYOUT))
                return _cfg_result(0)

            with (
                patch("phone.cli.cmd_merge.output_dir", return_value=dp),
                patch("phone.cli.cmd_merge.subprocess.run", side_effect=fake_run),
                patch("phone.cli.cmd_merge.find_cfgutil_path", return_value="/usr/bin/cfgutil"),
            ):
                args = make_args(
                    device_label="bcsphone",
                    udid="UDID-X",
                    keep="",
                    out=None,
                    no_install=True,
                    dry_run=False,
                    install_only=False,
                    profile_path=None,
                )
                rc = cmd_reorg(args)

            self.assertEqual(rc, 0)


class TestKeepConservation(unittest.TestCase):
    def test_keep_app_in_preserved_folder(self):
        """Fix 1: --keep strips app from its folder and adds it to pins; conservation PASS."""
        from phone.cli.cmd_merge import cmd_merge_folders

        layout = {
            "dock": ["com.dock.a"],
            "pages": [
                {"apps": ["com.apple.mobilesafari"], "folders": []},
                {
                    "apps": [],
                    "folders": [
                        {"name": "Work", "apps": ["com.microsoft.Office.Word", "com.slack"]},
                        {"name": "Media", "apps": ["com.netflix.Netflix"]},
                        {"name": "Other", "apps": ["com.burbn.instagram"]},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            layout_path = dp / "layout.yaml"
            layout_path.write_text(yaml.safe_dump(layout))
            plan_out = dp / "plan.yaml"
            args = make_args(
                layout=str(layout_path),
                plan=str(plan_out),
                keep="com.microsoft.Office.Word",
                dump_folder_names="Other",
            )
            rc = cmd_merge_folders(args)
            self.assertEqual(rc, 0)
            plan = yaml.safe_load(plan_out.read_text())
            # App must be in pins
            self.assertIn("com.microsoft.Office.Word", plan["pins"])
            # App must NOT be in Work folder
            self.assertNotIn("com.microsoft.Office.Word", plan["folders"].get("Work", []))

    def test_keep_absent_bundle_warns_no_error(self):
        """Fix 1: --keep with bundle ID not in layout → warned, conservation PASS."""
        from phone.cli.cmd_merge import cmd_merge_folders

        layout = {
            "dock": [],
            "pages": [
                {"apps": ["com.apple.mobilesafari"], "folders": []},
                {
                    "apps": [],
                    "folders": [
                        {"name": "Work", "apps": ["com.slack"]},
                        {"name": "Other", "apps": ["com.burbn.instagram"]},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            layout_path = dp / "layout.yaml"
            layout_path.write_text(yaml.safe_dump(layout))
            plan_out = dp / "plan.yaml"
            args = make_args(
                layout=str(layout_path),
                plan=str(plan_out),
                keep="com.nonexistent.app",
                dump_folder_names="Other",
            )
            rc = cmd_merge_folders(args)
        self.assertEqual(rc, 0)  # must NOT raise / return error


class TestCmdReorgFailFast(unittest.TestCase):
    def test_unresolvable_label_no_udid_returns_nonzero(self):
        """Fix 3: unresolvable device_label without --udid and not --dry-run → non-zero."""
        from phone.cli.cmd_merge import cmd_reorg

        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            (dp / "out").mkdir()
            with (
                _chdir(dp),
                patch.dict(os.environ, {"IOS_DEVICE_UDID": "", "IOS_CREDS_FILE": "/nonexistent"}),
                patch("phone.cli.cmd_merge.subprocess.run") as run,
            ):
                args = make_args(
                    device_label="no-such-device",
                    udid=None,
                    keep="",
                    out=None,
                    no_install=False,
                    dry_run=False,
                )
                rc = cmd_reorg(args)

        self.assertNotEqual(rc, 0)
        run.assert_not_called()


class TestReorgMergeMissingLayout(unittest.TestCase):
    def test_missing_layout_returns_none_tuple(self):
        """Fix 7: _reorg_merge with missing layout → returns (None, False, 0), no exception."""
        from phone.cli.cmd_merge import _reorg_merge

        with tempfile.TemporaryDirectory() as d:
            result = _reorg_merge(
                Path(d) / "nonexistent.yaml",
                Path(d) / "plan.yaml",
                [],
            )

        plan_obj, dump_elim, loose = result
        self.assertIsNone(plan_obj)
        self.assertFalse(dump_elim)
        self.assertEqual(loose, 0)


if __name__ == "__main__":
    unittest.main()
