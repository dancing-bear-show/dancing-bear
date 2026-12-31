"""`llm flows` serves curated .llm/FLOWS.yaml flows, and every flow command is real.

The catalog is the built mail/phone flows plus the curated sections of
.llm/FLOWS.yaml. Before this merge only the built flows were listed, so the
curated ones (qwen, maintenance, calendar, ...) were invisible to the CLI that
CONTEXT.md names as their entry point.
"""

from __future__ import annotations

import contextlib
import io
import shlex
import subprocess
import tempfile
import unittest
from argparse import Namespace
from functools import cache
from pathlib import Path
from typing import Any
from unittest import mock

from core import llm_handlers
from core.agentic_schema import build_schema_json
from core.llm_flows import (
    CURATED_FILENAME,
    CURATED_TAG,
    load_curated_flows,
    merge_flows,
)
from tests.core_tests.test_capsule_parser_drift import (
    APPS,
    REPO_ROOT,
    _collect_problems,
    _index,
    _match_prefix,
    _parse_tokens,
    _schema,
)

CURATED_PATH = REPO_ROOT / ".llm" / CURATED_FILENAME

SAMPLE_YAML = """\
curated:
  qwen:
    - id: q_one
      desc: First
      cmd: ./bin/qwen pin-model
    - id: q_two
      desc: Second
      steps:
        - "# comment"
        - ./bin/worker status
  misc:
    - id: m_one
      desc: Third
      cmd: make test
"""


def _args(**kw: Any) -> Namespace:
    base: dict[str, Any] = {
        "list": False,
        "id": None,
        "tags": None,
        "format": "md",
        "write": None,
        "stdout": True,
    }
    base.update(kw)
    return Namespace(**base)


def _run_flows(args: Namespace, curated_dir: Path) -> tuple[int, str, str]:
    """Run `_handle_flows` against a temp repo root; return (rc, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(llm_handlers, "repo_root", return_value=curated_dir),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        rc = llm_handlers._handle_flows(args, Path("unused"))
    return rc, out.getvalue(), err.getvalue()


class _TempRepo(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".llm").mkdir()

    def write_flows(self, text: str) -> None:
        (self.root / ".llm" / CURATED_FILENAME).write_text(text, encoding="utf-8")


class TestLoadCuratedFlows(_TempRepo):
    def test_normalizes_sections_to_flow_shape(self) -> None:
        self.write_flows(SAMPLE_YAML)
        flows = load_curated_flows(self.root / ".llm" / CURATED_FILENAME)
        by_id = {f["id"]: f for f in flows}
        self.assertEqual(set(by_id), {"q_one", "q_two", "m_one"})
        self.assertEqual(by_id["q_one"]["tags"], ["qwen", CURATED_TAG])
        self.assertEqual(by_id["q_one"]["title"], "First")
        self.assertEqual(by_id["q_one"]["commands"], ["./bin/qwen pin-model"])
        self.assertEqual(by_id["q_two"]["commands"], ["# comment", "./bin/worker status"])

    def test_missing_file_yields_no_flows(self) -> None:
        self.assertEqual(load_curated_flows(self.root / ".llm" / CURATED_FILENAME), [])


class TestMergeFlows(unittest.TestCase):
    def test_keeps_built_then_curated(self) -> None:
        built = [{"id": "a"}]
        curated = [{"id": "b"}]
        self.assertEqual([f["id"] for f in merge_flows(built, curated)], ["a", "b"])

    def test_duplicate_id_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate flow id: a"):
            merge_flows([{"id": "a"}], [{"id": "a"}])


class TestHandleFlows(_TempRepo):
    def setUp(self) -> None:
        super().setUp()
        self.write_flows(SAMPLE_YAML)
        patcher = mock.patch.object(
            llm_handlers, "_mail_flows", return_value=[{"id": "built.x", "tags": ["gmail"]}]
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_list_includes_curated_and_built(self) -> None:
        rc, out, _ = _run_flows(_args(list=True), self.root)
        self.assertEqual(rc, 0)
        self.assertIn("- q_one (qwen, curated)", out)
        self.assertIn("- built.x (gmail)", out)

    def test_id_detail_found_for_curated_flow(self) -> None:
        rc, out, _ = _run_flows(_args(id="q_two"), self.root)
        self.assertEqual(rc, 0)
        self.assertIn("id: q_two", out)
        self.assertIn("./bin/worker status", out)
        self.assertNotIn("not found", out)

    def test_unknown_id_reports_not_found(self) -> None:
        _, out, _ = _run_flows(_args(id="nope"), self.root)
        self.assertIn("(flow not found)", out)

    def test_tags_filter_applies_to_curated_flows(self) -> None:
        _, out, _ = _run_flows(_args(list=True, tags="qwen"), self.root)
        self.assertIn("q_one", out)
        self.assertIn("q_two", out)
        self.assertNotIn("m_one", out)
        self.assertNotIn("built.x", out)

    def test_duplicate_id_fails_loudly(self) -> None:
        self.write_flows("curated:\n  s:\n    - id: built.x\n      cmd: make test\n")
        rc, out, err = _run_flows(_args(list=True), self.root)
        self.assertEqual(rc, 1)
        self.assertIn("duplicate flow id: built.x", err)
        self.assertEqual(out, "")


# --- contract: every repo command in every flow resolves against a real parser ---


def _llm_schema() -> dict:
    return build_schema_json(llm_handlers._build_repo_parser())


@cache
def _app_index(app: str) -> tuple[dict[str, set[str]], set[str]]:
    """(subpath -> flags, boolean flags) for ``app``, from its own parser."""
    if app == "llm":
        return _index(_llm_schema())
    return _index(_schema(tuple(APPS[app][0])))


def _app_for(tokens: list[str]) -> tuple[str, list[str]] | None:
    """Map the leading tokens to (app, remaining tokens); None for non-repo commands."""
    if tokens[0] == "./bin/llm":
        return "llm", tokens[1:]
    for app, prefixes in APPS.items():
        rest = _match_prefix(tokens, prefixes)
        if rest is not None:
            return app, rest
    return None


def _help_ok(tokens: list[str]) -> bool:
    """Fallback for a wrapper without a schema: its subcommand path accepts --help."""
    subs, _ = _parse_tokens(tokens[1:], frozenset())
    proc = subprocess.run(  # nosec B603 - argv is a repo-local ./bin wrapper from FLOWS.yaml/build_flows plus --help
        [str(REPO_ROOT / tokens[0]), *subs, "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc.returncode == 0


def command_problems(command: str) -> list[str]:
    """Return problems for one flow command line; [] when it is real or not ours."""
    if command.lstrip().startswith("#"):
        return []
    tokens = shlex.split(command)
    if not tokens or not tokens[0].startswith("./bin/"):
        return []
    wrapper = REPO_ROOT / tokens[0]
    if not wrapper.exists():
        return [f"{tokens[0]} does not exist  ({command})"]
    resolved = _app_for(tokens)
    if resolved is not None:
        app, rest = resolved
        index, booleans = _app_index(app)
        subs, flags = _parse_tokens(rest, booleans)
        return _collect_problems([(subs, flags, command)], index)
    return [] if _help_ok(tokens) else [f"subcommand path rejected by --help  ({command})"]


def _all_flows() -> list[dict[str, Any]]:
    from mail import agentic

    built = [*agentic._mail_flows(), *agentic._ios_flows()]
    return merge_flows(built, load_curated_flows(CURATED_PATH))


class TestFlowCommandsAreReal(unittest.TestCase):
    maxDiff = None

    def test_every_flow_command_resolves(self) -> None:
        problems: list[str] = []
        for flow in _all_flows():
            for command in flow.get("commands") or []:
                problems.extend(f"{flow['id']}: {p}" for p in command_problems(command))
        self.assertEqual(problems, [], "flows reference commands the CLIs reject")

    def test_catalog_has_no_duplicate_ids(self) -> None:
        # merge_flows raises on a duplicate; reaching here means none exist.
        self.assertGreater(len(_all_flows()), 0)

    def test_curated_flows_are_served_by_the_real_catalog(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = llm_handlers._handle_flows(_args(id="qwen_patch_enqueue"), Path("unused"))
        self.assertEqual(rc, 0)
        self.assertIn("id: qwen_patch_enqueue", out.getvalue())

    # Non-match side: the checker must reject what is not real.

    def test_bogus_subcommand_is_rejected(self) -> None:
        self.assertTrue(command_problems("./bin/mail bogus-subcommand --out x.yaml"))

    def test_bogus_flag_is_rejected(self) -> None:
        self.assertTrue(command_problems("./bin/mail filters plan --no-such-flag"))

    def test_missing_wrapper_is_rejected(self) -> None:
        self.assertTrue(command_problems("./bin/no-such-wrapper run"))

    def test_bogus_subcommand_after_global_flag_is_rejected(self) -> None:
        self.assertTrue(command_problems("./bin/mail --profile p bogus-subcommand"))

    def test_real_commands_pass(self) -> None:
        self.assertEqual(
            command_problems("./bin/mail --profile p filters plan --config c.yaml"), []
        )
        self.assertEqual(command_problems("./bin/llm flows --list"), [])
        self.assertEqual(command_problems("make test"), [])
        self.assertEqual(command_problems("# a comment ./bin/mail bogus"), [])

    def test_bogus_llm_subcommand_is_rejected(self) -> None:
        self.assertTrue(command_problems("./bin/llm bogus"))


if __name__ == "__main__":
    unittest.main()
