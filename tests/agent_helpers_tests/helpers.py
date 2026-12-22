"""Shared helpers for agent_helpers tests."""

from __future__ import annotations

import json
import os
import unittest.mock
from collections.abc import Sequence
from pathlib import Path

from agent_helpers import catalog as tc
from agent_helpers.cli import main
from core.gitutil import run_git
from tests.fixtures import TempDirMixin, capture_stderr, capture_stdout, write_csv_content

__all__ = [
    "SHA",
    "AggregateBase",
    "_TmpCase",
    "_git",
    "_m",
    "_tgt",
    "run_json",
    "run_main",
    "write",
]


def run_main(argv: list[str]) -> tuple[int, str, str]:
    """Run the CLI in-process; return (exit code, stdout, stderr)."""
    with capture_stdout() as out, capture_stderr() as err:
        rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


def run_json(argv: list[str]) -> dict:
    """Run the CLI and parse its stdout as one JSON object; assert exit 0."""
    rc, out, err = run_main(argv)
    if rc != 0:
        raise AssertionError(f"exit {rc}: stdout={out!r} stderr={err!r}")
    return json.loads(out)


def write(directory: str, name: str, text: str) -> str:
    """Write ``text`` to ``directory/name`` and return the path."""
    return write_csv_content(os.path.join(directory, name), text)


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


def _git(cwd: Path, *args: str) -> str:
    """Run git in a temp repo; GIT_DIR & co. are scrubbed so it never touches another repo."""
    run = run_git(["-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd)
    if not run.ok:
        raise AssertionError(f"git {args} failed: {run.stderr}")
    return run.stdout.strip()
