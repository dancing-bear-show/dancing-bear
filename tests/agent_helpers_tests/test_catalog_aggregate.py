"""Tests for the ``test-catalog`` group: aggregate and malformed-input handling."""

from __future__ import annotations

import json
import unittest.mock
from pathlib import Path

from agent_helpers import catalog as tc
from tests.agent_helpers_tests.helpers import (
    SHA,
    AggregateBase,
    _m,
    _tgt,
)


class AggregateTests(AggregateBase):
    def test_gap_rule(self) -> None:
        ws = self.make_workspace(
            [("t/test_a.py", "T", n) for n in ("test_h", "test_hs_h", "test_hs_s", "test_u")],
            {
                "t/test_a.py": [
                    _m("T", "test_h", ["happy"], [_tgt("m", "only_happy")]),
                    _m("T", "test_hs_h", ["happy"], [_tgt("m", "both")]),
                    _m("T", "test_hs_s", ["sad"], [_tgt("m", "both")]),
                    _m("T", "test_u", ["unassigned"], [_tgt("m", "only_unassigned")]),
                ]
            },
        )
        cls, gaps = self.run_aggregate(ws)
        self.assertEqual([i["symbol"] for i in gaps["items"]], ["only_happy"])
        self.assertEqual(gaps["gap_count"], 1)
        self.assertEqual(gaps["distinct_symbols"], 2)  # only_unassigned has no happy/sad evidence
        self.assertEqual(gaps["skipped_unassigned_only"], 1)
        self.assertEqual(gaps["source_sha"], SHA)
        self.assertEqual(
            cls["totals"], {"happy": 2, "sad": 1, "unassigned": 1, "methods": 4, "files": 1}
        )
        self.assertEqual([u["method"] for u in cls["unassigned"]], ["test_u"])
        item = gaps["items"][0]
        self.assertEqual(item["suggested_sad_cases"], tc.SUGGESTED_SAD_CASES)
        self.assertEqual(item["test_file"], "t/test_a.py")

    def test_multi_category_counts_in_each_and_is_not_unassigned(self) -> None:
        ws = self.make_workspace(
            [("t/test_a.py", None, "test_x")],
            {"t/test_a.py": [_m(None, "test_x", ["happy", "sad"], [_tgt("m", "s")])]},
        )
        cls, gaps = self.run_aggregate(ws)
        self.assertEqual(
            (cls["totals"]["happy"], cls["totals"]["sad"], cls["totals"]["unassigned"]), (1, 1, 0)
        )
        self.assertEqual(gaps["items"], [])

    def test_non_test_entries_skipped_and_modules_canonicalised(self) -> None:
        ws = self.make_workspace(
            [("t/test_a.py", "T", "test_x")],
            {
                "t/test_a.py": [
                    _m("T", "test_x", ["happy"], [_tgt("src/pkg/mod.py", "f")]),
                    _m("T", None, ["happy"]),
                    _m("T", "helper", ["happy"]),
                ]
            },
        )
        cls, gaps = self.run_aggregate(ws)
        self.assertEqual(cls["non_test_methods_skipped"], 2)
        self.assertEqual(cls["totals"]["methods"], 1)
        self.assertEqual(gaps["items"][0]["module"], "pkg.mod")

    def test_ordering_test_file_and_examples(self) -> None:
        shards = {
            "t/test_a.py": [_m(None, "test_a1", ["happy"], [_tgt("m", "s1")])],
            "t/test_b.py": [
                _m(None, f"test_b{i}", ["happy"], [_tgt("m", "s1"), _tgt("m", "s2")])
                for i in range(7)
            ],
        }
        inv = [(f, None, m["method"]) for f, ms in shards.items() for m in ms]
        _, gaps = self.run_aggregate(self.make_workspace(inv, shards))
        self.assertEqual([i["symbol"] for i in gaps["items"]], ["s1", "s2"])  # 8 happy before 7
        s1 = gaps["items"][0]
        self.assertEqual(s1["test_file"], "t/test_b.py")
        self.assertEqual(len(s1["happy_examples"]), 5)
        self.assertEqual(s1["happy_examples"], sorted(s1["happy_examples"]))
        self.assertEqual(s1["happy_test_count"], 8)

    def test_slug_filename_safe_and_collision_disambiguated(self) -> None:
        shards = {
            "t/test_a.py": [
                _m(
                    None,
                    "test_1",
                    ["happy"],
                    [_tgt("a.b", "c"), _tgt("a_b", "c"), _tgt("m", "__init__")],
                ),
            ]
        }
        _, gaps = self.run_aggregate(self.make_workspace([("t/test_a.py", None, "test_1")], shards))
        slugs = [i["slug"] for i in gaps["items"]]
        self.assertEqual(len(slugs), 3)
        self.assertEqual(len(set(slugs)), 3)  # a.b/c and a_b/c both slugify to a_b__c
        for slug in slugs:
            self.assertRegex(slug, r"^[A-Za-z0-9_]+$")
        self.assertEqual(tc.gap_slug("phone.cli", "ios-export"), "phone_cli__ios_export")
        self.assertEqual(tc.gap_slug("m", "__init__"), "m____init")

    def test_inherited_entries_feed_gap_matrix_not_category_totals(self) -> None:
        shards = {
            "t/test_a.py": [
                _m("T", "test_own", ["happy"], [_tgt("m", "x")]),
                _m("T", "test_from_mixin", ["happy"], [_tgt("m", "y", "low")]),
            ]
        }
        cls, gaps = self.run_aggregate(
            self.make_workspace([("t/test_a.py", "T", "test_own")], shards)
        )
        self.assertEqual(cls["totals"]["happy"], 1)
        self.assertEqual(cls["totals"]["methods"], 2)
        self.assertEqual(cls["inherited_entries_not_in_file_ast"], 1)
        by_symbol = {i["symbol"]: i for i in gaps["items"]}
        self.assertTrue(by_symbol["y"]["only_inherited_coverage"])
        self.assertTrue(by_symbol["y"]["only_low_confidence"])
        self.assertFalse(by_symbol["x"]["only_inherited_coverage"])
        self.assertFalse(by_symbol["x"]["only_low_confidence"])

    def test_reconciliation_buckets(self) -> None:
        shards = {
            "t/test_a.py": [
                _m("T", "test_ok", ["happy"]),
                _m("Sub", "test_shared", ["happy"]),  # name exists in inventory under another class
                _m("Sub", "test_mixin_only", ["happy"]),  # name exists nowhere in inventory
            ]
        }
        inv = [
            ("t/test_a.py", "T", "test_ok"),
            ("t/test_a.py", "T", "test_lost"),  # inventoried, never classified
            ("t/test_b.py", "B", "test_shared"),
        ]
        cls, _ = self.run_aggregate(
            self.make_workspace(inv, shards, batch_files=["t/test_a.py", "t/test_b.py"])
        )
        rec = cls["reconciliation"]
        self.assertEqual(rec["inventoried_without_classification"]["count"], 2)
        self.assertIn(
            "test_lost", [m["method"] for m in rec["inventoried_without_classification"]["items"]]
        )
        self.assertEqual(
            rec["shard_entries_not_in_inventory"], {"count": 2, "inherited": 1, "other": 1}
        )
        self.assertEqual(rec["batch_files_without_shard"], {"count": 1, "items": ["t/test_b.py"]})

    def test_clean_run_reconciles_to_zero(self) -> None:
        shards = {"t/test_a.py": [_m(None, "test_ok", ["happy"])]}
        cls, _ = self.run_aggregate(self.make_workspace([("t/test_a.py", None, "test_ok")], shards))
        rec = cls["reconciliation"]
        self.assertEqual(rec["inventoried_without_classification"]["count"], 0)
        self.assertEqual(rec["shard_entries_not_in_inventory"]["count"], 0)
        self.assertEqual(rec["batch_files_without_shard"]["count"], 0)

    def test_duplicate_shard_entries_counted_once(self) -> None:
        dup = _m(None, "test_ok", ["happy"], [_tgt("m", "s")])
        shards = {"t/test_a.py": [dup, dict(dup)]}
        cls, gaps = self.run_aggregate(
            self.make_workspace([("t/test_a.py", None, "test_ok")], shards)
        )
        self.assertEqual(cls["totals"]["methods"], 1)
        self.assertEqual(gaps["items"][0]["happy_test_count"], 1)


class MalformedInputTests(AggregateBase):
    def good_ws(self) -> str:
        shards = {"t/test_a.py": [_m(None, "test_ok", ["happy"], [_tgt("m", "s")])]}
        return self.make_workspace([("t/test_a.py", None, "test_ok")], shards)

    def shard_dir(self, ws: str) -> Path:
        return Path(ws) / "outputs" / "shards"

    def test_invalid_json_shard_reported_not_raised(self) -> None:
        ws = self.good_ws()
        (self.shard_dir(ws) / "zz_bad.json").write_text("{not json", encoding="utf-8")
        cls, _ = self.run_aggregate(ws)
        bad = cls["reconciliation"]["bad_shards"]
        self.assertEqual(bad["count"], 1)
        self.assertEqual(bad["items"][0]["shard"], "zz_bad.json")
        self.assertIn("JSONDecodeError", bad["items"][0]["error"])
        self.assertEqual(cls["totals"]["happy"], 1)  # the good shard still counts

    def test_good_shards_report_no_bad_shards(self) -> None:
        cls, _ = self.run_aggregate(self.good_ws())
        self.assertEqual(cls["reconciliation"]["bad_shards"], {"count": 0, "items": []})

    def test_non_dict_and_non_list_methods_shards_are_bad(self) -> None:
        ws = self.good_ws()
        (self.shard_dir(ws) / "a_list.json").write_text("[1, 2]", encoding="utf-8")
        (self.shard_dir(ws) / "b_methods.json").write_text(
            json.dumps({"file": "t/x.py", "methods": {"a": 1}}), encoding="utf-8"
        )
        cls, _ = self.run_aggregate(ws)
        items = cls["reconciliation"]["bad_shards"]["items"]
        self.assertEqual([i["shard"] for i in items], ["a_list.json", "b_methods.json"])
        self.assertIn("expected an object", items[0]["error"])
        self.assertIn("expected a list", items[1]["error"])

    def test_malformed_inventory_returns_error_and_writes_nothing(self) -> None:
        cases = {
            "test-methods.json": ["[]", '{"methods": {"a": 1}}', '{"methods": [{"line": 1}]}'],
            "batch-list.json": ["[]", '{"items": {"a": 1}}'],
        }
        for name, bodies in cases.items():
            for body in bodies:
                with self.subTest(name=name, body=body):
                    ws = self.good_ws()
                    out = Path(ws) / "outputs"
                    (out / name).write_text(body, encoding="utf-8")
                    with unittest.mock.patch.object(tc, "head_sha", return_value=SHA):
                        result = tc.aggregate(ws)
                    self.assertIn("unreadable inventory", result["error"])
                    self.assertFalse((out / "classification.json").exists())
                    self.assertFalse((out / "sad-path-gaps.json").exists())

    def test_inventory_entry_without_cls_still_matches(self) -> None:
        ws = self.good_ws()
        path = Path(ws) / "outputs" / "test-methods.json"
        path.write_text(json.dumps({"methods": [{"file": "t/test_a.py", "method": "test_ok"}]}))
        with unittest.mock.patch.object(tc, "head_sha", return_value=SHA):
            result = tc.aggregate(ws)
        self.assertNotIn("error", result)
        self.assertEqual(result["reconciliation"]["inventoried_without_classification"], 0)
        # an unclassified entry missing cls/line is listed, not a KeyError
        methods = [
            {"file": "t/test_a.py", "method": "test_ok"},
            {"file": "t/b.py", "method": "test_x"},
        ]
        path.write_text(json.dumps({"methods": methods}))
        cls, _ = self.run_aggregate(ws)
        missing = cls["reconciliation"]["inventoried_without_classification"]
        self.assertEqual(missing["count"], 1)
        self.assertEqual(missing["items"][0]["method"], "test_x")
        self.assertIsNone(missing["items"][0]["cls"])

    def test_malformed_targets_and_cls_are_recorded_not_dropped_silently(self) -> None:
        cls, _ = self.run_aggregate(self.good_ws())
        self.assertEqual(cls["reconciliation"]["malformed_entries"], {"count": 0, "examples": []})
        shards = {
            "t/test_a.py": [
                _m(None, "test_str", ["happy"], [_tgt("m", "s")]) | {"targets": "m.s"},
                _m(None, "test_el", ["happy"], [_tgt("m", "s"), {"module": "m"}]),
                _m(None, "test_cls", ["happy"], [_tgt("m", "s")]) | {"cls": ["A"]},
                _m(None, "test_empty", ["happy"], []),
            ]
        }
        inv = [("t/test_a.py", None, n) for n in ("test_str", "test_el", "test_empty")]
        cls, _ = self.run_aggregate(self.make_workspace(inv, shards))
        bad = cls["reconciliation"]["malformed_entries"]
        problems = {e["method"]: e["problem"] for e in bad["examples"]}
        self.assertEqual(bad["count"], 3)
        self.assertIn("targets is str", problems["test_str"])
        self.assertIn("1 target(s) missing", problems["test_el"])
        self.assertIn("cls is list", problems["test_cls"])
        self.assertNotIn("test_empty", problems)  # an empty list is allowed
        self.assertEqual(cls["totals"]["happy"], 3)  # list-cls entry dropped, others kept

    def test_non_dict_method_entry_is_skipped_not_fatal(self) -> None:
        ws = self.good_ws()
        shard = self.shard_dir(ws) / "t_test_a_py.json"
        data = json.loads(shard.read_text())
        data["methods"].append("oops")
        shard.write_text(json.dumps(data))
        cls, _ = self.run_aggregate(ws)
        self.assertEqual(cls["non_test_methods_skipped"], 1)
        self.assertEqual(cls["reconciliation"]["bad_shards"]["count"], 0)

    def test_empty_and_unknown_categories_tracked(self) -> None:
        shards = {
            "t/test_a.py": [
                _m(None, "test_empty", []),
                _m(None, "test_typo", ["hapy"]),
                _m(None, "test_mixed", ["happy", "bogus"]),
                _m(None, "test_fine", ["sad"]),
            ]
        }
        inv = [("t/test_a.py", None, m["method"]) for m in shards["t/test_a.py"]]
        cls, _ = self.run_aggregate(self.make_workspace(inv, shards))
        inv_cat = cls["reconciliation"]["invalid_category_entries"]
        self.assertEqual(inv_cat["count"], 3)
        self.assertEqual(
            sorted(e["method"] for e in inv_cat["examples"]),
            ["test_empty", "test_mixed", "test_typo"],
        )
        self.assertEqual(inv_cat["examples"][0]["categories"], [])

    def test_invalid_category_examples_capped(self) -> None:
        methods = [_m(None, f"test_{i}", []) for i in range(25)]
        inv = [("t/test_a.py", None, m["method"]) for m in methods]
        cls, _ = self.run_aggregate(self.make_workspace(inv, {"t/test_a.py": methods}))
        inv_cat = cls["reconciliation"]["invalid_category_entries"]
        self.assertEqual(inv_cat["count"], 25)
        self.assertEqual(len(inv_cat["examples"]), tc.MAX_EXAMPLES)

    def test_valid_categories_not_flagged(self) -> None:
        shards = {
            "t/test_a.py": [
                _m(None, "test_a", ["happy", "sad"]),
                _m(None, "test_b", ["unassigned"]),
            ]
        }
        inv = [("t/test_a.py", None, "test_a"), ("t/test_a.py", None, "test_b")]
        cls, _ = self.run_aggregate(self.make_workspace(inv, shards))
        self.assertEqual(cls["reconciliation"]["invalid_category_entries"]["count"], 0)

    def test_non_list_categories_counted_invalid(self) -> None:
        entry = _m(None, "test_a", [])
        entry["categories"] = "happy"
        shards = {"t/test_a.py": [entry]}
        cls, _ = self.run_aggregate(self.make_workspace([("t/test_a.py", None, "test_a")], shards))
        self.assertEqual(cls["reconciliation"]["invalid_category_entries"]["count"], 1)

    def test_inventory_parse_errors_flow_into_reconciliation(self) -> None:
        ws = self.good_ws()
        path = Path(ws) / "outputs" / "test-methods.json"
        data = json.loads(path.read_text())
        data["parse_errors"] = [{"file": "t/test_bad.py", "error": "SyntaxError: x"}]
        path.write_text(json.dumps(data))
        cls, _ = self.run_aggregate(ws)
        self.assertEqual(cls["reconciliation"]["inventory_parse_errors"]["count"], 1)

    def test_legacy_inventory_without_parse_errors_key(self) -> None:
        cls, _ = self.run_aggregate(self.good_ws())
        self.assertEqual(cls["reconciliation"]["inventory_parse_errors"]["count"], 0)


if __name__ == "__main__":
    unittest.main()
