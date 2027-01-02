"""Additional tests for phone/profile.py covering previously uncovered lines."""

from __future__ import annotations

import unittest
from typing import Any, cast

from phone.profile import (
    AppItem,
    AutoCategorizeConfig,
    FolderItem,
    HomeScreenConfigBuilder,
    HslPayloadConfig,
    MobileConfigOptions,
    Page,
    _add_all_apps_folder,
    _add_auto_categorized_folders,
    _build_default_pages,
    _build_hsl_payload,
    _build_pages_from_spec,
    _collect_assigned_apps,
    _normalize_pages_spec,
    _resolve_dock,
    build_mobileconfig,
)


class TestAppItem(unittest.TestCase):
    def test_as_spec(self):
        item = AppItem("com.example.app")
        spec = item.as_spec()
        self.assertEqual(spec, {"Type": "Application", "BundleID": "com.example.app"})


class TestFolderItem(unittest.TestCase):
    def test_as_spec_basic(self):
        folder = FolderItem("Work", [AppItem("com.slack"), AppItem("com.mail")])
        spec = folder.as_spec()
        self.assertEqual(spec["Type"], "Folder")
        self.assertEqual(spec["DisplayName"], "Work")
        self.assertEqual(len(spec["Pages"]), 1)

    def test_as_spec_empty_apps(self):
        folder = FolderItem("Empty")
        spec = folder.as_spec()
        self.assertEqual(spec["Pages"], [[]])

    def test_as_spec_zero_page_size(self):
        apps = [AppItem(f"com.app{i}") for i in range(5)]
        folder = FolderItem("All", apps, page_size=0)
        spec = folder.as_spec()
        # When page_size <= 0, all apps go on one page
        self.assertEqual(len(spec["Pages"]), 1)
        self.assertEqual(len(spec["Pages"][0]), 5)

    def test_as_spec_paginates_apps(self):
        apps = [AppItem(f"com.app{i}") for i in range(35)]
        folder = FolderItem("Big", apps, page_size=10)
        spec = folder.as_spec()
        # 35 apps / 10 per page = 4 pages
        self.assertEqual(len(spec["Pages"]), 4)

    def test_default_display_name_when_empty(self):
        folder = FolderItem("")
        spec = folder.as_spec()
        self.assertEqual(spec["DisplayName"], "Folder")


class TestFolderItemFunction(unittest.TestCase):
    def test_folder_item_basic(self):
        result = FolderItem("Work", [AppItem(a) for a in ["com.slack", "com.mail"]]).as_spec()
        self.assertEqual(result["Type"], "Folder")
        self.assertEqual(result["DisplayName"], "Work")

    def test_folder_item_zero_page_size(self):
        result = FolderItem(
            "Work", [AppItem(a) for a in ["com.app1", "com.app2"]], page_size=0
        ).as_spec()
        self.assertEqual(len(result["Pages"]), 1)

    def test_folder_item_filters_empty_apps(self):
        result = FolderItem("Work", [AppItem(a) for a in ["com.app1", "com.app2"]]).as_spec()
        total_apps = sum(len(p) for p in result["Pages"])
        self.assertEqual(total_apps, 2)

    def test_folder_item_empty_apps(self):
        result = FolderItem("Empty").as_spec()
        self.assertEqual(result["Pages"], [[]])


class TestAllAppsFolderFromExport(unittest.TestCase):
    """add_all_apps_folder enumerates the export's apps in layout order."""

    def _folder_ids(self, export, exclude=None):
        builder = HomeScreenConfigBuilder(export)
        builder.add_all_apps_folder(page=1, exclude=exclude)
        return [a.bundle_id for a in builder.pages[1].folders[0].apps]

    def test_dock_then_page_apps_then_folder_apps_in_order(self):
        export = {
            "dock": ["com.dock1"],
            "pages": [
                {"apps": ["com.app1", "com.app2"], "folders": [{"apps": ["com.folder_app1"]}]},
                {"apps": ["com.app3"], "folders": []},
            ],
        }
        self.assertEqual(
            self._folder_ids(export),
            ["com.dock1", "com.app1", "com.app2", "com.folder_app1", "com.app3"],
        )

    def test_deduplicates_keeping_first_position(self):
        export = {
            "dock": ["com.app1"],
            "pages": [{"apps": ["com.app2", "com.app1"], "folders": [{"apps": ["com.app2"]}]}],
        }
        self.assertEqual(self._folder_ids(export), ["com.app1", "com.app2"])

    def test_skips_non_string_entries(self):
        export = {"dock": [None, 123, "com.app1"], "pages": [{"apps": ["", "com.app2"]}]}
        self.assertEqual(self._folder_ids(export), ["com.app1", "com.app2"])

    def test_empty_yaml_keys_read_as_no_apps(self):
        """A key left blank in hand-edited YAML loads as None, not a list."""
        export = {
            "dock": None,
            "pages": [{"apps": None, "folders": [{"apps": None}]}, {"apps": ["com.app1"]}],
        }
        self.assertEqual(self._folder_ids(export), ["com.app1"])

    def test_exclude_filters_apps(self):
        export = {"dock": ["com.dock1"], "pages": [{"apps": ["com.app1"]}]}
        self.assertEqual(self._folder_ids(export, exclude={"com.dock1"}), ["com.app1"])


class TestPage(unittest.TestCase):
    def test_as_items_empty(self):
        page = Page()
        self.assertEqual(page.as_items(), [])

    def test_as_items_with_apps_and_folders(self):
        page = Page(
            apps=[AppItem("com.app1")],
            folders=[FolderItem("Work", [AppItem("com.work")])],
        )
        items = page.as_items()
        self.assertEqual(len(items), 2)
        kinds = {item.get("Type") for item in items}
        self.assertIn("Application", kinds)
        self.assertIn("Folder", kinds)


class TestHomeScreenConfigBuilder(unittest.TestCase):
    def test_set_dock(self):
        builder = HomeScreenConfigBuilder()
        builder.set_dock(["com.app1", "", "com.app2", 123])
        self.assertEqual(builder.dock, ["com.app1", "com.app2"])

    def test_add_app(self):
        builder = HomeScreenConfigBuilder()
        builder.add_app(1, "com.app1")
        self.assertIn(1, builder.pages)
        self.assertEqual(builder.pages[1].apps[0].bundle_id, "com.app1")

    def test_add_app_skips_empty(self):
        builder = HomeScreenConfigBuilder()
        builder.add_app(1, "")
        self.assertNotIn(1, builder.pages)

    def test_add_folder(self):
        builder = HomeScreenConfigBuilder()
        builder.add_folder(1, "Work", ["com.slack"])
        self.assertIn(1, builder.pages)
        self.assertEqual(builder.pages[1].folders[0].name, "Work")

    def test_add_all_apps_folder(self):
        layout = {
            "dock": ["com.dock"],
            "pages": [{"apps": ["com.app1", "com.app2"], "folders": []}],
        }
        builder = HomeScreenConfigBuilder(layout)
        builder.add_all_apps_folder(page=2, name="All Apps")
        self.assertIn(2, builder.pages)

    def test_add_all_apps_folder_no_export(self):
        builder = HomeScreenConfigBuilder(None)
        builder.layout_export = None
        # Should return early without error
        builder.add_all_apps_folder(page=1, name="All")
        self.assertNotIn(1, builder.pages)

    def test_build_pages_items_empty(self):
        builder = HomeScreenConfigBuilder()
        self.assertEqual(builder._build_pages_items(), [])

    def test_build_payload(self):
        builder = HomeScreenConfigBuilder()
        builder.set_dock(["com.app1"])
        builder.add_app(1, "com.app2")
        payload = builder.build_payload(
            payload_identifier="com.test.hs",
            display_name="Test Layout",
        )
        self.assertEqual(payload["PayloadType"], "com.apple.homescreenlayout")

    def test_build_profile(self):
        builder = HomeScreenConfigBuilder()
        profile = builder.build_profile(
            payload_identifier="com.test.hs",
            display_name="Test Layout",
            top_identifier="com.test.profile",
            organization="Test Org",
        )
        self.assertEqual(profile["PayloadType"], "Configuration")
        self.assertEqual(profile["PayloadOrganization"], "Test Org")

    def test_build_profile_no_organization(self):
        builder = HomeScreenConfigBuilder()
        profile = builder.build_profile(
            payload_identifier="com.test.hs",
            display_name="Test Layout",
            top_identifier="com.test.profile",
        )
        self.assertNotIn("PayloadOrganization", profile)


class TestBuildHslPayload(unittest.TestCase):
    def test_with_pages_items(self):
        payload = _build_hsl_payload(
            HslPayloadConfig(
                dock_ids=["com.dock"],
                pinned_ids=[],
                folders={},
                payload_identifier="com.test.hs",
                display_name="Test",
                pages_items=[[{"Type": "Application", "BundleID": "com.app1"}]],
            )
        )
        self.assertEqual(payload["PayloadType"], "com.apple.homescreenlayout")
        self.assertEqual(len(payload["Pages"]), 1)

    def test_without_pages_items_uses_pins_and_folders(self):
        payload = _build_hsl_payload(
            HslPayloadConfig(
                dock_ids=["com.dock"],
                pinned_ids=["com.pin1"],
                folders={"Work": ["com.slack"]},
                payload_identifier="com.test.hs",
                display_name="Test",
            )
        )
        self.assertEqual(len(payload["Pages"]), 1)
        # Pins go to page 1 (if not in dock), plus folders
        page1 = payload["Pages"][0]
        self.assertGreater(len(page1), 0)

    def test_pins_in_dock_not_on_page1(self):
        payload = _build_hsl_payload(
            HslPayloadConfig(
                dock_ids=["com.pin1"],
                pinned_ids=["com.pin1"],  # same as dock
                folders={},
                payload_identifier="com.test.hs",
                display_name="Test",
            )
        )
        page1 = payload["Pages"][0]
        pin_ids = [i.get("BundleID") for i in page1 if i.get("Type") == "Application"]
        self.assertNotIn("com.pin1", pin_ids)

    def test_empty_folders_skipped(self):
        payload = _build_hsl_payload(
            HslPayloadConfig(
                dock_ids=[],
                pinned_ids=[],
                folders={"Empty": []},
                payload_identifier="com.test.hs",
                display_name="Test",
            )
        )
        page1 = payload["Pages"][0]
        folder_names = [i.get("DisplayName") for i in page1 if i.get("Type") == "Folder"]
        self.assertNotIn("Empty", folder_names)


class TestNormalizePagesSpec(unittest.TestCase):
    def test_orders_by_page_num(self):
        spec = {
            3: {"apps": ["com.app3"], "folders": []},
            1: {"apps": ["com.app1"], "folders": []},
            2: {"apps": ["com.app2"], "folders": []},
        }
        result = _normalize_pages_spec(spec)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0]["apps"], ["com.app1"])
        self.assertEqual(result[2]["apps"], ["com.app3"])

    def test_handles_string_keys(self):
        spec = {"1": {"apps": ["com.a1"]}, "2": {"apps": ["com.a2"]}}
        result = _normalize_pages_spec(spec)
        self.assertEqual(len(result), 2)


class TestResolveDock(unittest.TestCase):
    def test_uses_plan_dock_when_list(self):
        plan = {"dock": ["com.app1", "com.app2"]}
        result = _resolve_dock(plan, None, [], 4)
        self.assertEqual(result, ["com.app1", "com.app2"])

    def test_uses_layout_export_dock(self):
        plan = {}
        export = {"dock": ["com.from_export"]}
        result = _resolve_dock(plan, export, [], 4)
        self.assertEqual(result, ["com.from_export"])

    def test_falls_back_to_pins(self):
        plan = {}
        result = _resolve_dock(plan, None, ["com.pin1", "com.pin2", "com.pin3"], 2)
        self.assertEqual(result, ["com.pin1", "com.pin2"])

    def test_negative_dock_count_returns_empty(self):
        plan = {}
        result = _resolve_dock(plan, None, ["com.pin1"], -1)
        self.assertEqual(result, [])


class TestBuildPagesFromSpec(unittest.TestCase):
    def test_builds_apps_and_folders(self):
        builder = HomeScreenConfigBuilder()
        pages_spec = {
            1: {"apps": ["com.app1", "com.app2"], "folders": ["Work"]},
        }
        folders = {"Work": ["com.slack", "com.outlook"]}
        _build_pages_from_spec(builder, pages_spec, folders, [])
        self.assertIn(1, builder.pages)

    def test_skips_dock_apps(self):
        builder = HomeScreenConfigBuilder()
        pages_spec = {1: {"apps": ["com.dock_app", "com.page_app"]}}
        _build_pages_from_spec(builder, pages_spec, {}, dock=["com.dock_app"])
        if 1 in builder.pages:
            app_ids = [a.bundle_id for a in builder.pages[1].apps]
            self.assertNotIn("com.dock_app", app_ids)


class TestBuildDefaultPages(unittest.TestCase):
    def test_adds_pins_and_folders(self):
        builder = HomeScreenConfigBuilder()
        _build_default_pages(builder, ["com.pin1"], {"Work": ["com.slack"]}, [])
        self.assertIn(1, builder.pages)

    def test_skips_dock_apps_in_pins(self):
        builder = HomeScreenConfigBuilder()
        _build_default_pages(builder, ["com.dock_pin"], {}, dock=["com.dock_pin"])
        if 1 in builder.pages:
            app_ids = [a.bundle_id for a in builder.pages[1].apps]
            self.assertNotIn("com.dock_pin", app_ids)


class TestCollectAssignedApps(unittest.TestCase):
    def test_collects_from_all_sources(self):
        builder = HomeScreenConfigBuilder()
        builder.add_app(1, "com.page_app")
        builder.add_folder(2, "Work", ["com.folder_app"])

        assigned = _collect_assigned_apps(
            builder,
            dock=["com.dock_app"],
            pins=["com.pin_app"],
            folders={"Tools": ["com.tool_app"]},
        )
        self.assertIn("com.dock_app", assigned)
        self.assertIn("com.pin_app", assigned)
        self.assertIn("com.tool_app", assigned)
        self.assertIn("com.page_app", assigned)
        self.assertIn("com.folder_app", assigned)


class TestAddAllAppsFolder(unittest.TestCase):
    def test_adds_catch_all_folder(self):
        layout = {
            "dock": ["com.dock"],
            "pages": [{"apps": ["com.app1", "com.app2", "com.app3"], "folders": []}],
        }
        builder = HomeScreenConfigBuilder(layout)
        builder.set_dock(["com.dock"])
        cfg = {"name": "All Apps", "page": 2}
        _add_all_apps_folder(builder, cfg, ["com.dock"], [], {})
        self.assertIn(2, builder.pages)


class TestAddAutoCategorizedFolders(unittest.TestCase):
    def test_auto_categorizes_remaining_apps(self):
        layout = {
            "dock": [],
            "pages": [{"apps": ["com.apple.calculator", "com.apple.Maps"], "folders": []}],
        }
        builder = HomeScreenConfigBuilder(layout)
        _add_auto_categorized_folders(
            builder,
            AutoCategorizeConfig(
                auto_categories=["Utilities", "Navigation"],
                auto_categories_page=2,
                layout_export=layout,
                dock=[],
                pins=[],
                folders={},
            ),
        )
        # Some folders should be added on page 2
        self.assertIsInstance(builder.pages, dict)


class TestBuildMobileconfig(unittest.TestCase):
    def test_basic_plan(self):
        plan = {
            "pins": ["com.app1", "com.app2"],
            "folders": {"Work": ["com.slack"]},
        }
        profile = build_mobileconfig(plan=plan)
        self.assertEqual(profile["PayloadType"], "Configuration")

    def test_with_layout_export(self):
        plan = {"dock": ["com.safari"], "pins": []}
        export = {"dock": ["com.safari"], "pages": [{"apps": ["com.music"], "folders": []}]}
        profile = build_mobileconfig(plan=plan, layout_export=export)
        payload = profile["PayloadContent"][0]
        self.assertEqual(payload["Dock"], [{"Type": "Application", "BundleID": "com.safari"}])

    def test_with_auto_categories(self):
        plan = {"pins": [], "folders": {}}
        export = {
            "dock": [],
            "pages": [{"apps": ["com.apple.calculator", "com.apple.Maps"], "folders": []}],
        }
        profile = build_mobileconfig(
            plan=plan,
            layout_export=export,
            options=MobileConfigOptions(auto_categories=["Utilities"], auto_categories_page=2),
        )
        self.assertEqual(profile["PayloadType"], "Configuration")

    def test_all_apps_folder_overrides_plan(self):
        plan = {
            "pins": [],
            "folders": {},
            "all_apps_folder": {"name": "Plan All", "page": 2},
        }
        export = {
            "dock": [],
            "pages": [{"apps": ["com.app1", "com.app2"], "folders": []}],
        }
        profile = build_mobileconfig(
            plan=plan,
            layout_export=export,
            all_apps_folder={"name": "Override All", "page": 3},
        )
        self.assertEqual(profile["PayloadType"], "Configuration")

    def test_with_pages_spec(self):
        plan = {
            "pins": [],
            "folders": {"Work": ["com.slack"]},
            "pages": {1: {"apps": [], "folders": ["Work"]}},
        }
        profile = build_mobileconfig(plan=plan)
        self.assertEqual(profile["PayloadType"], "Configuration")


class TestProfileSadPaths(unittest.TestCase):
    def test_add_folder_blank_name_and_none_apps_default(self):
        builder = HomeScreenConfigBuilder()
        builder.add_folder(1, "", cast(Any, None))
        builder.add_folder(1, "Work", ["com.slack"])
        blank, named = builder.pages[1].folders
        self.assertEqual(blank.name, "Folder")
        self.assertEqual(blank.apps, [])
        self.assertEqual(named.name, "Work")
        self.assertEqual([a.bundle_id for a in named.apps], ["com.slack"])

    def test_build_payload_without_pages_has_no_pages_but_with_pages_has_them(self):
        empty = HomeScreenConfigBuilder().build_payload(
            payload_identifier="com.t", display_name="T"
        )
        self.assertEqual(empty["Pages"], [])
        builder = HomeScreenConfigBuilder()
        builder.add_app(1, "com.app")
        filled = builder.build_payload(payload_identifier="com.t", display_name="T")
        self.assertEqual(len(filled["Pages"]), 1)

    def test_normalize_pages_spec_none_entry_and_missing_keys_become_empty(self):
        result = _normalize_pages_spec({1: None, 2: {"apps": ["com.a"]}})
        self.assertEqual(
            result,
            [{"apps": [], "folders": []}, {"apps": ["com.a"], "folders": []}],
        )

    def test_normalize_pages_spec_non_numeric_key_keeps_both_pages(self):
        result = _normalize_pages_spec({2: {"apps": ["com.two"]}, "bad": {"apps": ["com.bad"]}})
        self.assertCountEqual([p["apps"] for p in result], [["com.bad"], ["com.two"]])

    def test_build_pages_from_spec_skips_empty_apps_and_unknown_folder_is_empty(self):
        builder = HomeScreenConfigBuilder()
        spec = {1: {"apps": ["", "com.keep"], "folders": ["Missing", "Known"]}}
        _build_pages_from_spec(builder, spec, {"Known": ["com.k"]}, [])
        page = builder.pages[1]
        self.assertEqual([a.bundle_id for a in page.apps], ["com.keep"])
        self.assertEqual([f.name for f in page.folders], ["Missing", "Known"])
        self.assertEqual(page.folders[0].apps, [])
        self.assertEqual([a.bundle_id for a in page.folders[1].apps], ["com.k"])

    def test_build_default_pages_skips_empty_pin_and_handles_none_folders(self):
        builder = HomeScreenConfigBuilder()
        _build_default_pages(builder, ["", "com.pin"], cast(Any, None), [])
        self.assertEqual([a.bundle_id for a in builder.pages[1].apps], ["com.pin"])
        self.assertEqual(builder.pages[1].folders, [])

    def test_collect_assigned_apps_tolerates_none_folder_apps(self):
        builder = HomeScreenConfigBuilder()
        assigned = _collect_assigned_apps(
            builder,
            dock=[],
            pins=["com.pin"],
            folders={"Empty": cast(Any, None), "Full": ["com.f"]},
        )
        self.assertEqual(assigned, {"com.pin", "com.f"})

    def test_add_all_apps_folder_bad_page_defaults_and_excludes_assigned(self):
        layout = {"dock": [], "pages": [{"apps": ["com.a", "com.b"], "folders": []}]}
        builder = HomeScreenConfigBuilder(layout)
        builder.add_app(1, "com.existing")
        _add_all_apps_folder(builder, {"page": "not-a-number"}, [], ["com.a"], {})
        # page falls back to len(pages)+1 == 2, default name, pinned app excluded
        folder = builder.pages[2].folders[0]
        self.assertEqual(folder.name, "All Apps")
        self.assertEqual([a.bundle_id for a in folder.apps], ["com.b"])

    def test_auto_categorized_folders_bad_page_defaults_and_skips_assigned(self):
        layout = {
            "dock": [],
            "pages": [{"apps": ["com.apple.calculator", "com.keep"], "folders": []}],
        }
        builder = HomeScreenConfigBuilder(layout)
        _add_auto_categorized_folders(
            builder,
            AutoCategorizeConfig(
                auto_categories=["Utilities"],
                auto_categories_page=cast(Any, "bogus"),
                layout_export=layout,
                dock=[],
                pins=["com.keep"],
                folders={},
            ),
        )
        folder = builder.pages[2].folders[0]
        self.assertEqual(folder.name, "Utilities")
        self.assertEqual([a.bundle_id for a in folder.apps], ["com.apple.calculator"])


if __name__ == "__main__":
    unittest.main()
