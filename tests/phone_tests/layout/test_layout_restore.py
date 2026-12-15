"""Faithful restore plan: export -> plan -> mobileconfig round trip."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from phone.cli.cmd_layout import cmd_plan
from phone.layout_merge import verify_conservation
from phone.layout_restore import restore_plan
from phone.profile import MobileConfigOptions, build_mobileconfig
from tests.phone_tests.cli.fixtures import make_args

EXPORT = {
    "dock": ["com.d.one", "com.d.two"],
    "pages": [
        {"apps": ["com.p1.a", "com.p1.b"], "folders": []},
        {
            "apps": ["com.p2.loose1", "com.p2.loose2"],
            "folders": [
                {"name": "Banks", "apps": [f"com.b.{i}" for i in range(12)]},
                {"name": "Camera", "apps": ["com.c.a"]},
            ],
        },
        {"apps": [], "folders": [{"name": "Banks", "apps": ["com.b2.a"]}]},
    ],
}


def _page_summary(items: list[dict]) -> tuple[list[str], list[tuple[str, list[str]]]]:
    apps = [i["BundleID"] for i in items if i["Type"] == "Application"]
    folders = [
        (i["DisplayName"], [a["BundleID"] for pg in i["Pages"] for a in pg])
        for i in items
        if i["Type"] == "Folder"
    ]
    return apps, folders


def _expected(export: dict) -> list[tuple[list[str], list[tuple[str, list[str]]]]]:
    return [
        (list(p["apps"]), [(f["name"], list(f["apps"])) for f in p["folders"]])
        for p in export["pages"]
    ]


class TestRestorePlan(unittest.TestCase):
    def test_plan_shape(self):
        plan = restore_plan(EXPORT).to_dict()
        self.assertEqual(plan["dock"], EXPORT["dock"])
        self.assertEqual(plan["pins"], ["com.p1.a", "com.p1.b"])
        self.assertEqual(plan["pages"]["2"]["apps"], ["com.p2.loose1", "com.p2.loose2"])
        self.assertEqual(plan["pages"]["2"]["folders"], ["Banks", "Camera"])
        self.assertEqual(plan["pages"]["3"]["folders"], ["Banks (2)"])
        self.assertEqual(plan["folders"]["Banks (2)"], ["com.b2.a"])

    def test_duplicate_folder_rename_warns(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            restore_plan(EXPORT)
        self.assertIn("duplicate folder 'Banks' on page 3 renamed to 'Banks (2)'", err.getvalue())

    def test_no_warning_without_duplicates(self):
        export = {"dock": [], "pages": [{"apps": [], "folders": [{"name": "A", "apps": ["x"]}]}]}
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            restore_plan(export)
        self.assertEqual(err.getvalue(), "")

    def test_conservation_counts_loose_apps_on_later_pages(self):
        plan = restore_plan(EXPORT).to_dict()
        verify_conservation(EXPORT, plan)  # loose page-2 apps must be counted
        plan["pages"]["2"]["apps"].remove("com.p2.loose1")
        with self.assertRaises(ValueError):
            verify_conservation(EXPORT, plan)

    def test_round_trip_through_profile_build(self):
        plan = restore_plan(EXPORT).to_dict()
        profile = build_mobileconfig(
            plan=plan,
            layout_export=EXPORT,
            options=MobileConfigOptions(folder_page_size=9),
        )
        payload = profile["PayloadContent"][0]
        self.assertEqual([d["BundleID"] for d in payload["Dock"]], EXPORT["dock"])
        got = [_page_summary(p) for p in payload["Pages"]]
        want = _expected(EXPORT)
        self.assertEqual(len(got), len(want))
        for (g_apps, g_folders), (w_apps, w_folders) in zip(got, want, strict=True):
            self.assertEqual(g_apps, w_apps)
            # duplicate folder names are suffixed in the plan; compare contents/order
            self.assertEqual([a for _, a in g_folders], [a for _, a in w_folders])
            self.assertEqual([n.split(" (")[0] for n, _ in g_folders], [n for n, _ in w_folders])

    def test_cli_faithful_flag_writes_restore_plan(self):
        with tempfile.TemporaryDirectory() as d:
            layout = Path(d) / "export.yaml"
            layout.write_text(yaml.safe_dump(EXPORT))
            out = Path(d) / "plan.yaml"
            rc = cmd_plan(make_args(layout=str(layout), out=str(out), faithful=True, backup=None))
            self.assertEqual(rc, 0)
            plan = yaml.safe_load(out.read_text())
        self.assertEqual(plan["dock"], EXPORT["dock"])
        self.assertIn("Camera", plan["folders"])
        self.assertNotIn("unassigned", plan)

    def test_cli_default_stays_scaffold(self):
        with tempfile.TemporaryDirectory() as d:
            layout = Path(d) / "export.yaml"
            layout.write_text(yaml.safe_dump(EXPORT))
            out = Path(d) / "plan.yaml"
            rc = cmd_plan(make_args(layout=str(layout), out=str(out), backup=None))
            self.assertEqual(rc, 0)
            plan = yaml.safe_load(out.read_text())
        self.assertIn("unassigned", plan)


if __name__ == "__main__":
    unittest.main()
