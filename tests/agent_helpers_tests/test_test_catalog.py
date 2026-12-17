"""Tests for the ``test-catalog`` group: inventory, aggregate, validate."""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from agent_helpers import test_catalog as tc
from tests.agent_helpers_tests.helpers import run_json, run_main

SHA = "a" * 40


def _tgt(module: str, symbol: str, conf: str = "high") -> dict:
    return {"module": module, "symbol": symbol, "confidence": conf}


def _m(
    cls: str | None,
    name: str | None,
    cats: list[str],
    targets: list[dict] | None = None,
    line: int = 1,
) -> dict:
    return {
        "cls": cls,
        "method": name,
        "line": line,
        "categories": cats,
        "reason": "r",
        "targets": targets or [],
    }


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write_json(self, rel: str, data: object) -> None:
        self.write(rel, json.dumps(data))


class InventoryTests(_TmpCase):
    def run_inventory(self, budget: int = 400) -> dict:
        self.enterContext(contextlib.chdir(self.root))
        return tc.inventory("tests", budget, str(self.root / "out"))

    def read(self, name: str) -> dict:
        return json.loads((self.root / "out" / name).read_text())

    def test_nesting_async_and_helpers(self) -> None:
        self.write(
            "tests/test_a.py",
            "def test_top():\n    pass\n\n"
            "class A:\n"
            "    def test_one(self): pass\n"
            "    def helper(self): pass\n"
            "    async def test_async(self): pass\n"
            "    class Inner:\n"
            "        def test_inner(self): pass\n"
            "    def test_after_inner(self): pass\n"
            "def helper_fn():\n"
            "    def test_nested_in_function(): pass\n",
        )
        self.write("tests/__init__.py", "def test_ignored(): pass\n")
        self.write("tests/conftest_like.py", "def test_not_collected(): pass\n")
        summary = self.run_inventory()
        rows = {
            (m["cls"], m["method"], m["line"]) for m in self.read("test-methods.json")["methods"]
        }
        self.assertEqual(
            rows,
            {
                (None, "test_top", 1),
                ("A", "test_one", 5),
                ("A", "test_async", 7),
                ("Inner", "test_inner", 9),
                ("A", "test_after_inner", 10),
            },
        )
        self.assertEqual(summary["total_methods"], 5)
        self.assertEqual(summary["files"], 1)
        files = {m["file"] for m in self.read("test-methods.json")["methods"]}
        self.assertEqual(files, {"tests/test_a.py"})

    def test_parse_error_recorded_not_fatal(self) -> None:
        self.write("tests/test_bad.py", "def test_x(:\n")
        self.write("tests/test_ok.py", "def test_y(): pass\n")
        summary = self.run_inventory()
        self.assertEqual([e["file"] for e in summary["parse_errors"]], ["tests/test_bad.py"])
        self.assertEqual(summary["total_methods"], 1)
        listed = [f["file"] for it in self.read("batch-list.json")["items"] for f in it["files"]]
        self.assertEqual(listed, ["tests/test_ok.py"])

    def test_files_without_tests_excluded_and_slugs(self) -> None:
        self.write("tests/sub/test_none.py", "x = 1\n")
        self.write("tests/sub/test_has.py", "def test_a(): pass\n")
        self.run_inventory()
        (item,) = self.read("batch-list.json")["items"]
        self.assertEqual(
            item["files"], [{"file": "tests/sub/test_has.py", "slug": "tests_sub_test_has_py"}]
        )
        self.assertEqual(item["method_count"], 1)

    def test_slug_collision_gets_distinct_suffix(self) -> None:
        slugs = tc.unique_slugs(
            ["tests/a_b/test_c.py", "tests/a_b_test/c.py", "tests/a/test_b_c.py"]
        )
        self.assertEqual(len(set(slugs.values())), 3)
        self.assertEqual(
            slugs["tests/a/test_b_c.py"], "tests_a_test_b_c_py"
        )  # unique -> unsuffixed
        clash = tc.unique_slugs(["x/a_b.py", "x_a/b.py"])
        self.assertNotEqual(clash["x/a_b.py"], clash["x_a/b.py"])

    def test_lpt_balance_and_determinism(self) -> None:
        counts = {"f1": 5, "f2": 4, "f3": 3, "f4": 3, "f5": 3, "f6": 2}  # total 20
        batches = tc.balance_batches(counts, 10)
        self.assertEqual(len(batches), 2)
        loads = sorted(sum(counts[f] for f in b) for b in batches)
        self.assertEqual(loads, [10, 10])
        self.assertEqual(batches, tc.balance_batches(dict(reversed(list(counts.items()))), 10))
        every = [f for b in batches for f in b]
        self.assertEqual(sorted(every), sorted(counts))

    def test_file_larger_than_budget_not_split_and_no_empty_batches(self) -> None:
        batches = tc.balance_batches({"big": 50, "small": 3}, 10)  # ceil(53/10)=6 bins, 2 used
        self.assertEqual(sorted(map(tuple, batches)), [("big",), ("small",)])
        self.assertTrue(all(batches))

    def test_budget_larger_than_total_gives_single_batch(self) -> None:
        self.assertEqual(tc.balance_batches({"a": 1, "b": 2}, 400), [["a", "b"]])
        self.assertEqual(tc.balance_batches({}, 400), [])

    def test_batch_count_matches_budget_ceiling(self) -> None:
        for i in range(10):
            body = "".join(f"def test_m{j}(): pass\n" for j in range(5))
            self.write(f"tests/test_f{i}.py", body)
        self.run_inventory(budget=20)  # 50 methods -> 3 batches
        items = self.read("batch-list.json")["items"]
        self.assertEqual([it["batch"] for it in items], [0, 1, 2])
        self.assertEqual(sum(it["method_count"] for it in items), 50)
        self.assertLessEqual(
            max(it["method_count"] for it in items) - min(it["method_count"] for it in items), 5
        )


class AggregateBase(_TmpCase):
    def make_workspace(
        self,
        inv: Sequence[tuple[str, str | None, str]],
        shards: dict[str, list[dict]],
        batch_files: list[str] | None = None,
    ) -> str:
        ws = self.root / "ws"
        self.write_json(
            "ws/outputs/test-methods.json",
            {"methods": [{"file": f, "cls": c, "method": m, "line": 1} for f, c, m in inv]},
        )
        files = batch_files if batch_files is not None else sorted(shards)
        self.write_json(
            "ws/outputs/batch-list.json",
            {
                "items": [
                    {"batch": 0, "files": [{"file": f, "slug": tc.file_slug(f)} for f in files]}
                ]
            },
        )
        for file, methods in shards.items():
            self.write_json(
                f"ws/outputs/shards/{tc.file_slug(file)}.json", {"file": file, "methods": methods}
            )
        return str(ws)

    def run_aggregate(self, ws: str) -> tuple[dict, dict]:
        with mock.patch.object(tc, "head_sha", return_value=SHA):
            tc.aggregate(ws)
        out = Path(ws) / "outputs"
        return (
            json.loads((out / "classification.json").read_text()),
            json.loads((out / "sad-path-gaps.json").read_text()),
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


class ValidateTests(AggregateBase):
    def build_valid(self) -> str:
        self.write("repo/t/test_a.py", "")
        shards = {"t/test_a.py": [_m(None, "test_ok", ["happy"], [_tgt("m", "s")])]}
        ws = self.make_workspace([("t/test_a.py", None, "test_ok")], shards)
        self.run_aggregate(ws)
        return ws

    def validate(self, ws: str, head: str | None = SHA) -> dict:
        with mock.patch.object(tc, "head_sha", return_value=head):
            return tc.validate(ws, str(self.root / "repo"))

    def status(self, result: dict) -> dict[str, str]:
        return {c["id"]: c["status"] for c in result["checks"]}

    def test_pass_and_summary_written(self) -> None:
        ws = self.build_valid()
        result = self.validate(ws)
        self.assertTrue(result["passed"])
        self.assertEqual(set(self.status(result).values()), {"PASS"})
        summary = (Path(ws) / "outputs" / "gate-summary.md").read_text()
        for needle in (
            "## Validation checks",
            "## Coverage reconciliation",
            "### Top 15 gaps",
            "### Unassigned",
        ):
            self.assertIn(needle, summary)
        self.assertIn("`m`", summary)

    def test_sha_drift_is_warn_not_fail(self) -> None:
        result = self.validate(self.build_valid(), head="b" * 40)
        self.assertEqual(self.status(result)["5"], "WARN")
        self.assertTrue(result["passed"])

    def test_missing_sha_fails(self) -> None:
        ws = self.build_valid()
        path = Path(ws) / "outputs" / "sad-path-gaps.json"
        gaps = json.loads(path.read_text())
        gaps["source_sha"] = None
        path.write_text(json.dumps(gaps))
        result = self.validate(ws)
        self.assertEqual(self.status(result)["5"], "FAIL")
        self.assertFalse(result["passed"])

    def test_unclassified_method_fails_reconciliation(self) -> None:
        ws = self.build_valid()
        path = Path(ws) / "outputs" / "test-methods.json"
        data = json.loads(path.read_text())
        data["methods"].append(
            {"file": "t/test_a.py", "cls": None, "method": "test_lost", "line": 9}
        )
        path.write_text(json.dumps(data))
        result = self.validate(ws)
        self.assertEqual(self.status(result)["6"], "FAIL")
        self.assertFalse(result["passed"])
        self.assertEqual(result["reconciliation"]["inventoried_without_classification"], 1)

    def test_batch_file_without_shard_fails_reconciliation(self) -> None:
        ws = self.build_valid()
        path = Path(ws) / "outputs" / "batch-list.json"
        data = json.loads(path.read_text())
        data["items"][0]["files"].append({"file": "t/test_missing.py", "slug": "x"})
        path.write_text(json.dumps(data))
        result = self.validate(ws)
        self.assertEqual(self.status(result)["6"], "FAIL")

    def test_extra_shard_entries_are_info_only(self) -> None:
        ws = self.build_valid()
        shard = Path(ws) / "outputs" / "shards" / "t_test_a_py.json"
        data = json.loads(shard.read_text())
        data["methods"].append(_m("Sub", "test_inherited", ["sad"]))
        shard.write_text(json.dumps(data))
        result = self.validate(ws)
        self.assertEqual(self.status(result)["6"], "PASS")
        self.assertEqual(result["reconciliation"]["extra_entries"]["count"], 1)

    def test_bad_items_fail_checks_2_and_3(self) -> None:
        ws = self.build_valid()
        path = Path(ws) / "outputs" / "sad-path-gaps.json"
        gaps = json.loads(path.read_text())
        good = gaps["items"][0]
        gaps["items"] = [
            good,
            dict(good),  # slug collision
            {
                **good,
                "slug": "p",
                "module": "a/b.py",
                "test_file": "t/nope.py",
                "happy_test_count": 0,
            },
        ]
        gaps["gap_count"] = 3
        path.write_text(json.dumps(gaps))
        status = self.status(self.validate(ws))
        self.assertEqual((status["1"], status["2"], status["3"]), ("PASS", "FAIL", "FAIL"))

    def test_contract_mixin_test_file_rejected(self) -> None:
        self.write("repo/t/base_contract.py", "")
        problems = tc._item_problems(
            {
                "slug": "s",
                "module": "m",
                "symbol": "x",
                "test_file": "t/base_contract.py",
                "happy_test_count": 1,
                "suggested_sad_cases": ["a"],
            },
            self.root / "repo",
        )
        self.assertTrue(any("abstract base" in p for p in problems))

    def test_gap_count_mismatch_and_totals_mismatch_fail(self) -> None:
        ws = self.build_valid()
        out = Path(ws) / "outputs"
        gaps = json.loads((out / "sad-path-gaps.json").read_text())
        gaps["gap_count"] = 99
        (out / "sad-path-gaps.json").write_text(json.dumps(gaps))
        cls = json.loads((out / "classification.json").read_text())
        cls["totals"]["happy"] = 5
        (out / "classification.json").write_text(json.dumps(cls))
        status = self.status(self.validate(ws))
        self.assertEqual((status["1"], status["4"]), ("FAIL", "FAIL"))

    def test_unreadable_inputs_fail_without_crash(self) -> None:
        (self.root / "empty" / "outputs").mkdir(parents=True)
        result = tc.validate(str(self.root / "empty"))
        self.assertFalse(result["passed"])


class CliTests(AggregateBase):
    def test_inventory_cli_json_and_usage_errors(self) -> None:
        self.write("tests/test_a.py", "def test_x(): pass\n")
        self.enterContext(contextlib.chdir(self.root))
        out = str(self.root / "o")
        result = run_json(["test-catalog", "inventory", "--tests-dir", "tests", "--out-dir", out])
        self.assertEqual((result["total_methods"], result["batches"]), (1, 1))
        rc, _, err = run_main(
            ["test-catalog", "inventory", "--tests-dir", "nope", "--out-dir", out]
        )
        self.assertEqual(rc, 2)
        self.assertIn("not a directory", err)
        rc, _, _ = run_main(["test-catalog", "inventory", "--method-budget", "0", "--out-dir", out])
        self.assertEqual(rc, 2)

    def test_aggregate_and_validate_cli(self) -> None:
        shards = {"t/test_a.py": [_m(None, "test_ok", ["happy"], [_tgt("m", "s")])]}
        ws = self.make_workspace([("t/test_a.py", None, "test_ok")], shards)
        agg = run_json(["test-catalog", "aggregate", "--workspace", ws])
        self.assertEqual(agg["gap_count"], 1)
        self.write("repo/t/test_a.py", "")
        val = run_json(
            ["test-catalog", "validate", "--workspace", ws, "--repo", str(self.root / "repo")]
        )
        self.assertIn("passed", val)
        rc, _, err = run_main(
            ["test-catalog", "aggregate", "--workspace", str(self.root / "missing")]
        )
        self.assertEqual(rc, 2)
        self.assertIn("shards", err)
        rc, _, _ = run_main(["test-catalog", "validate", "--workspace", str(self.root / "missing")])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
