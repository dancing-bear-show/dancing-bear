"""Tests for the ``test-catalog`` group: inventory, aggregate, validate."""

from __future__ import annotations

import contextlib
import json
import unittest.mock
from collections.abc import Sequence
from pathlib import Path

from agent_helpers import catalog as tc
from agent_helpers import catalog_gate as gate
from core.gitutil import run_git
from tests.agent_helpers_tests.helpers import run_json, run_main
from tests.fixtures import TempDirMixin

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


class _TmpCase(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = Path(self.tmpdir).resolve()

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
        persisted = self.read("test-methods.json")["parse_errors"]
        self.assertEqual([e["file"] for e in persisted], ["tests/test_bad.py"])
        self.assertIn("SyntaxError", persisted[0]["error"])

    def test_clean_scan_persists_empty_parse_errors(self) -> None:
        self.write("tests/test_ok.py", "def test_y(): pass\n")
        self.run_inventory()
        self.assertEqual(self.read("test-methods.json")["parse_errors"], [])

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
        with unittest.mock.patch.object(tc, "head_sha", return_value=SHA):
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


def _git(cwd: Path, *args: str) -> str:
    """Run git in a temp repo; GIT_DIR & co. are scrubbed so it never touches another repo."""
    run = run_git(["-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd)
    if not run.ok:
        raise AssertionError(f"git {args} failed: {run.stderr}")
    return run.stdout.strip()


class HeadShaTests(_TmpCase):
    def git(self, *args: str) -> str:
        return _git(self.root, *args)

    def test_resolves_real_head(self) -> None:
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        sha = tc.head_sha(str(self.root))
        self.assertEqual(sha, self.git("rev-parse", "HEAD"))
        self.assertRegex(str(sha), r"^[0-9a-f]{40}$")

    def test_none_when_not_a_repo_or_no_commit(self) -> None:
        self.assertIsNone(tc.head_sha(str(self.root)))
        self.git("init", "-q")
        self.assertIsNone(tc.head_sha(str(self.root)))  # no commits yet


class ValidateTests(AggregateBase):
    def build_valid(self) -> str:
        self.write("repo/t/test_a.py", "")
        shards = {"t/test_a.py": [_m(None, "test_ok", ["happy"], [_tgt("m", "s")])]}
        ws = self.make_workspace([("t/test_a.py", None, "test_ok")], shards)
        self.run_aggregate(ws)
        return ws

    def validate(self, ws: str, head: str | None = SHA) -> dict:
        with unittest.mock.patch.object(tc, "head_sha", return_value=head):
            return gate.validate(ws, str(self.root / "repo"))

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

    def test_real_unresolvable_head_warns(self) -> None:
        ws = self.build_valid()
        # no mock: repo dir is not a git repo, so the real head_sha returns None
        result = gate.validate(ws, str(self.root / "repo"))
        self.assertEqual(self.status(result)["5"], "WARN")
        self.assertIn("unresolvable", result["checks"][4]["detail"])
        self.assertTrue(result["passed"])

    def test_real_head_matching_source_sha_passes(self) -> None:
        ws = self.build_valid()
        repo = self.root / "repo"
        for args in (("init", "-q"), ("commit", "-q", "--allow-empty", "-m", "x")):
            _git(repo, *args)
        sha = tc.head_sha(str(repo))
        path = Path(ws) / "outputs" / "sad-path-gaps.json"
        gaps = json.loads(path.read_text())
        gaps["source_sha"] = sha
        path.write_text(json.dumps(gaps))
        result = gate.validate(ws, str(repo))
        self.assertEqual(self.status(result)["5"], "PASS")
        gaps["source_sha"] = "c" * 40
        path.write_text(json.dumps(gaps))
        self.assertEqual(self.status(gate.validate(ws, str(repo)))["5"], "WARN")

    def test_bad_shard_fails_check_6_and_is_listed(self) -> None:
        ws = self.build_valid()
        (Path(ws) / "outputs" / "shards" / "zz.json").write_text("{not json", encoding="utf-8")
        result = self.validate(ws)
        self.assertEqual(self.status(result)["6"], "FAIL")
        self.assertFalse(result["passed"])
        summary = (Path(ws) / "outputs" / "gate-summary.md").read_text()
        self.assertIn("bad shard `zz.json`", summary)

    def test_malformed_entry_fails_check_6_and_is_listed(self) -> None:
        ws = self.build_valid()
        self.assertEqual(self.status(self.validate(ws))["6"], "PASS")
        shard = Path(ws) / "outputs" / "shards" / "t_test_a_py.json"
        data = json.loads(shard.read_text())
        data["methods"][0]["targets"] = "m.s"
        shard.write_text(json.dumps(data))
        result = self.validate(ws)
        self.assertEqual(self.status(result)["6"], "FAIL")
        self.assertIn("malformed_entries=1", result["checks"][5]["detail"])
        summary = (Path(ws) / "outputs" / "gate-summary.md").read_text()
        self.assertIn("malformed entry `t/test_a.py` :: `test_ok`", summary)

    def test_non_dict_shard_does_not_raise_in_validate(self) -> None:
        ws = self.build_valid()
        (Path(ws) / "outputs" / "shards" / "zz.json").write_text("[]", encoding="utf-8")
        self.assertEqual(self.status(self.validate(ws))["6"], "FAIL")

    def test_non_object_matrix_or_classification_fails_but_writes_summary(self) -> None:
        for name, failing in (("sad-path-gaps.json", "1"), ("classification.json", "4")):
            with self.subTest(name=name):
                ws = self.build_valid()
                summary = Path(ws) / "outputs" / "gate-summary.md"
                self.assertTrue(self.validate(ws)["passed"])  # well-formed baseline
                summary.unlink()
                (Path(ws) / "outputs" / name).write_text("[]", encoding="utf-8")
                result = self.validate(ws)
                self.assertFalse(result["passed"])
                self.assertEqual(self.status(result)[failing], "FAIL")
                self.assertTrue(summary.is_file())

    def test_non_object_inventory_is_check_0_not_a_crash(self) -> None:
        ws = self.build_valid()
        self.assertNotIn("0", self.status(self.validate(ws)))
        (Path(ws) / "outputs" / "test-methods.json").write_text("[]", encoding="utf-8")
        result = self.validate(ws)
        self.assertFalse(result["passed"])
        self.assertEqual(self.status(result), {"0": "FAIL"})
        self.assertIn("expected an object", result["checks"][0]["detail"])

    def test_invalid_category_fails_check_4_only_when_present(self) -> None:
        ws = self.build_valid()
        self.assertEqual(self.status(self.validate(ws))["4"], "PASS")
        shard = Path(ws) / "outputs" / "shards" / "t_test_a_py.json"
        data = json.loads(shard.read_text())
        data["methods"][0]["categories"] = ["hapy"]
        shard.write_text(json.dumps(data))
        self.run_aggregate(ws)
        result = self.validate(ws)
        self.assertEqual(self.status(result)["4"], "FAIL")
        self.assertIn("invalid_category_entries=1", result["checks"][3]["detail"])
        summary = (Path(ws) / "outputs" / "gate-summary.md").read_text()
        self.assertIn("invalid categories `t/test_a.py` :: `test_ok`", summary)

    def test_empty_categories_fail_check_4(self) -> None:
        ws = self.build_valid()
        shard = Path(ws) / "outputs" / "shards" / "t_test_a_py.json"
        data = json.loads(shard.read_text())
        data["methods"][0]["categories"] = []
        shard.write_text(json.dumps(data))
        self.assertEqual(self.status(self.validate(ws))["4"], "FAIL")

    def test_inventory_parse_errors_fail_check_6_and_are_listed(self) -> None:
        ws = self.build_valid()
        path = Path(ws) / "outputs" / "test-methods.json"
        data = json.loads(path.read_text())
        data["parse_errors"] = [{"file": "t/test_bad.py", "error": "SyntaxError: x"}]
        path.write_text(json.dumps(data))
        result = self.validate(ws)
        self.assertEqual(self.status(result)["6"], "FAIL")
        summary = (Path(ws) / "outputs" / "gate-summary.md").read_text()
        self.assertIn("inventory parse error `t/test_bad.py`", summary)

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

    def test_non_object_item_fails_check_2_and_summary_still_written(self) -> None:
        ws = self.build_valid()
        path = Path(ws) / "outputs" / "sad-path-gaps.json"
        summary = Path(ws) / "outputs" / "gate-summary.md"
        gaps = json.loads(path.read_text())
        self.assertEqual(self.status(self.validate(ws))["2"], "PASS")
        summary.unlink()
        gaps["items"].append("oops")
        gaps["gap_count"] = len(gaps["items"])
        path.write_text(json.dumps(gaps))
        result = self.validate(ws)
        self.assertEqual(self.status(result)["2"], "FAIL")
        self.assertTrue(summary.is_file())
        self.assertIn("`m`", summary.read_text())  # the well-formed item is still listed

    def test_contract_mixin_test_file_rejected(self) -> None:
        self.write("repo/t/base_contract.py", "")
        problems = gate._item_problems(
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
        result = gate.validate(str(self.root / "empty"))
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
        self.assertIs(val["passed"], True)
        self.assertEqual({c["id"] for c in val["checks"]}, {"1", "2", "3", "4", "5", "6"})
        summary = (Path(ws) / "outputs" / "gate-summary.md").read_text()
        self.assertEqual(val["summary_path"], str(Path(ws) / "outputs" / "gate-summary.md"))
        for check_id in "123456":
            self.assertRegex(summary, rf"\| {check_id} \| \*\*(PASS|WARN)\*\* \|")
        self.assertNotIn("**FAIL**", summary)
        rc, _, err = run_main(
            ["test-catalog", "aggregate", "--workspace", str(self.root / "missing")]
        )
        self.assertEqual(rc, 2)
        self.assertIn("shards", err)
        rc, _, _ = run_main(["test-catalog", "validate", "--workspace", str(self.root / "missing")])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
