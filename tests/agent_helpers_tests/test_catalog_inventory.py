"""Tests for the ``test-catalog`` group: inventory, head SHA resolution and CLI wiring."""

from __future__ import annotations

import contextlib
import json
import unittest.mock
from pathlib import Path

from agent_helpers import catalog as tc
from tests.agent_helpers_tests.helpers import (
    AggregateBase,
    _git,
    _m,
    _tgt,
    _TmpCase,
    run_json,
    run_main,
)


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
