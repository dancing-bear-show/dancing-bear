"""Tests for workflow render-dispatch: per-stage prompts written to dispatch/."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from workflow.cli import main

_WORKFLOW = "workflows/demo/worker-queue-fanout.yaml"
_STAGES = ["list-domains", "check-domain", "qb-babysit-queue"]


def _run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _tree(root: Path) -> dict[str, bytes | None]:
    """Relative path -> file bytes (None for directories) for everything under root."""
    return {
        str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
    }


class RenderDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        code, out, err = _run("init-workspace", _WORKFLOW, "--base-dir", tmp.name)
        self.assertEqual(code, 0, err)
        self.ws = Path(out.strip())
        self.dispatch = self.ws / "dispatch"

    def _dispatch_files(self) -> list[str]:
        return sorted(p.name for p in self.dispatch.iterdir())

    def test_renders_every_stage(self) -> None:
        code, out, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 0, err)
        files = self._dispatch_files()
        self.assertEqual(len(files), 2 * len(_STAGES))
        json_files = [f for f in files if f.endswith(".json")]
        self.assertEqual(len(json_files), len(_STAGES))
        for name in json_files:
            data = json.loads((self.dispatch / name).read_text())
            prompt = (self.dispatch / name.replace(".json", ".prompt.md")).read_text()
            self.assertTrue(prompt)
            self.assertEqual(prompt, data["prompt"])
            self.assertEqual(name, f"{data['stage_index']:03d}-{data['stage_name']}.json")
        self.assertEqual(
            sorted(json.loads((self.dispatch / f).read_text())["stage_name"] for f in json_files),
            sorted(_STAGES),
        )
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), len(_STAGES))
        self.assertRegex(lines[0], r"^\d{3} \S+ \S+ \d+$")

    def test_json_format_lists_paths(self) -> None:
        code, out, _ = _run("render-dispatch", str(self.ws), "--format", "json")
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(sorted(r["stage"] for r in rows), sorted(_STAGES))
        for row in rows:
            self.assertEqual(
                set(row),
                {"stage", "index", "agent_type", "prompt_chars", "json_path", "prompt_path"},
            )
            self.assertGreater(row["prompt_chars"], 0)
            self.assertTrue(Path(row["json_path"]).is_absolute())
            self.assertTrue(Path(row["json_path"]).is_file())
            self.assertTrue(Path(row["prompt_path"]).is_file())

    def test_relative_workspace_yields_absolute_paths(self) -> None:
        rel = os.path.relpath(self.ws)
        self.assertFalse(Path(rel).is_absolute())
        code, out, err = _run("render-dispatch", rel, "--format", "json")
        self.assertEqual(code, 0, err)
        for row in json.loads(out):
            self.assertTrue(Path(row["json_path"]).is_absolute())
            self.assertTrue(Path(row["prompt_path"]).is_absolute())

    def test_plan_drift_exits_1_and_writes_nothing(self) -> None:
        plan_path = self.ws / "plan.json"
        plan = json.loads(plan_path.read_text())
        plan["parallel_groups"].append({"group": 99, "stages": ["old-stage"], "parallelism": 1})
        plan_path.write_text(json.dumps(plan))
        before = _tree(self.ws)
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 1)
        self.assertIn("old-stage", err)
        self.assertIn("changed since init-workspace", err)
        self.assertEqual(_tree(self.ws), before)

    def test_plan_reorder_exits_1_and_writes_nothing(self) -> None:
        plan_path = self.ws / "plan.json"
        plan = json.loads(plan_path.read_text())
        names = [n for g in plan["parallel_groups"] for n in g["stages"]]
        reordered = list(reversed(names))
        self.assertNotEqual(reordered, names)
        plan["parallel_groups"] = [{"group": 0, "stages": reordered, "parallelism": 1}]
        plan_path.write_text(json.dumps(plan))
        before = _tree(self.ws)
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 1)
        self.assertIn("changed since init-workspace", err)
        self.assertEqual(_tree(self.ws), before)

    def test_missing_plan_skips_drift_check(self) -> None:
        (self.ws / "plan.json").unlink()
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self._dispatch_files()), 2 * len(_STAGES))

    def test_stage_subset_writes_only_that_stage(self) -> None:
        code, _, err = _run("render-dispatch", str(self.ws), "--stage", "check-domain")
        self.assertEqual(code, 0, err)
        files = self._dispatch_files()
        self.assertEqual(len(files), 2)
        self.assertTrue(all("check-domain" in f for f in files))

    def test_unknown_stage_exits_1_and_writes_nothing(self) -> None:
        before = _tree(self.ws)
        code, _, err = _run(
            "render-dispatch", str(self.ws), "--stage", "check-domain", "--stage", "nope"
        )
        self.assertEqual(code, 1)
        self.assertIn("nope", err)
        self.assertEqual(_tree(self.ws), before)

    def test_missing_manifest_exits_1(self) -> None:
        (self.ws / "manifest.json").unlink()
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 1)
        self.assertIn("manifest.json", err)
        self.assertEqual(self._dispatch_files(), [])

    def test_missing_workspace_exits_1(self) -> None:
        code, _, err = _run("render-dispatch", str(self.ws / "absent"))
        self.assertEqual(code, 1)
        self.assertTrue(err)

    def test_unparseable_manifest_exits_1(self) -> None:
        (self.ws / "manifest.json").write_text("{not json")
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 1)
        self.assertIn("manifest.json", err)
        self.assertEqual(self._dispatch_files(), [])

    def test_missing_yaml_exits_1(self) -> None:
        manifest = json.loads((self.ws / "manifest.json").read_text())
        manifest["yaml_path"] = str(self.ws / "gone.yaml")
        (self.ws / "manifest.json").write_text(json.dumps(manifest))
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 1)
        self.assertTrue(err)
        self.assertEqual(self._dispatch_files(), [])

    def test_writes_only_under_dispatch(self) -> None:
        before = _tree(self.ws)
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 0, err)
        after = _tree(self.ws)
        changed = {k for k in after if before.get(k, "absent") != after[k]}
        self.assertTrue(changed)
        self.assertTrue(all(k.startswith("dispatch/") for k in changed), changed)
        self.assertEqual(list((self.ws / "stages").iterdir()), [])
        self.assertEqual(list((self.ws / "outputs").iterdir()), [])

    def test_rerun_is_idempotent_and_overwrites(self) -> None:
        _run("render-dispatch", str(self.ws))
        first = _tree(self.dispatch)
        stale = next(self.dispatch.glob("*.prompt.md"))
        stale.write_text("stale")
        code, _, err = _run("render-dispatch", str(self.ws))
        self.assertEqual(code, 0, err)
        self.assertEqual(_tree(self.dispatch), first)


if __name__ == "__main__":
    unittest.main()
