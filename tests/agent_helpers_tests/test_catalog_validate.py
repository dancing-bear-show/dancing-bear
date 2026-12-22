"""Tests for the ``test-catalog`` group: validate."""

from __future__ import annotations

import json
import unittest.mock
from pathlib import Path

from agent_helpers import catalog as tc
from agent_helpers import catalog_gate as gate
from tests.agent_helpers_tests.helpers import (
    SHA,
    AggregateBase,
    _git,
    _m,
    _tgt,
)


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


if __name__ == "__main__":
    unittest.main()
