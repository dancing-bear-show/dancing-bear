"""Baseline-rot ratchet, stage --check guards matching engine rules, and coverage running through bin/py.

Contract tests for the SHIPPED workflow catalog under ``workflows/``.

Every other test in this package builds synthetic YAML in a tmp_path fixture,
which exercises the engine but never the 57 workflow definitions the repo
actually ships. A definition could therefore be committed with a broken DAG,
a dangling ``depends_on``, or a stage whose contract is silently discarded at
dispatch, and nothing in ``make test`` or CI would notice — ``./bin/workflow
lint`` is a thing an author has to remember to run by hand.

These tests close that gap. They read the real files and assert properties
that must hold for every shipped workflow, so a broken definition fails the
suite rather than failing at run time in front of a user.

Scope note: this is a *static* contract check, not an execution test. It
proves each definition parses, compiles and declares its stages coherently —
not that the agents it spawns do the right thing.
"""

from __future__ import annotations

import re
import unittest
from collections.abc import Iterator
from pathlib import Path

from tests.workflow_tests.shipped_catalog_helpers import (
    _CATEGORY_COMPLIANCE,
    REPO_ROOT,
    _baseline,
    _catalog_files,
    _is_fragment,
    _iter_stages,
    _load_raw,
    _stage_key,
)
from workflow.parser import parse_workflow


class TestBaselineDoesNotRot(unittest.TestCase):
    """The grandfathered list must shrink as workflows are repaired.

    Without this, a baseline becomes a place violations go to be forgotten:
    a stage could be fixed and its entry would linger, quietly re-permitting
    the same defect if it were ever reintroduced. Failing on a stale entry
    forces the file to track reality.
    """

    def test_baseline_never_grows(self) -> None:
        """A ratchet that can be widened is not a ratchet.

        The gates above compare against whatever this file currently says, so
        a new violation could be waved through by appending its key here —
        the test stays green and the ratchet has been loosened rather than
        tightened, silently and in the same commit that introduced the
        defect.

        A merge-base comparison would be the stronger check, but is not
        available: this file does not exist on main yet, so `git show
        main:<path>` fails and the gate would be vacuous on the very branch
        that introduces it. A hard ceiling is enforceable today and needs no
        git access, which also keeps it working in a shallow CI checkout.

        Lower these numbers when you repair a violation; the rot tests above
        already force removal of entries that no longer apply. Raising one is
        a deliberate act that shows up in review as exactly what it is.
        """
        ceilings = {
            "validate_stage_missing_validation_block": 18,
            "validate_stage_long_description": 55,
            "isolated_stage_without_commit": 5,
            # 9 -> 12: open-pr includes code-review-swarm, so the fragment's three
            # fan-out warnings (already baselined under code-review) recur with
            # a swarm- prefix. Same defect, one fix: fan-out writes_to cannot name
            # {index} paths.
            # 12 -> 15: cli-expansion-build includes code-review-swarm (prefix
            # review), so the same three fan-out warnings recur once more.
            # 15 -> 18: forms-domain-build includes it too (prefix review).
            "reads_from_upstream_without_writes_to": 18,
        }
        baseline = _baseline()

        self.assertEqual(
            sorted(baseline),
            sorted(ceilings),
            "baseline categories changed — add the new category to the "
            "ceilings map in this test (and to _CATEGORY_COMPLIANCE), or "
            "remove the stale one. An uncapped category can grow freely.",
        )

        grown = [
            f"{cat}: {len(baseline[cat])} entries, ceiling {cap}"
            for cat, cap in ceilings.items()
            if len(baseline[cat]) > cap
        ]
        self.assertEqual(
            grown,
            [],
            "baseline grew — a new violation was grandfathered instead of "
            "fixed:\n  " + "\n  ".join(grown) + "\n"
            "Fix the violation. If the growth is genuinely intended, raise "
            "the ceiling in this test in the same commit so the widening is "
            "visible in review.",
        )

    def test_every_baselined_entry_still_names_a_real_stage(self) -> None:
        """A baseline entry pointing at a deleted file or stage is stale.

        Resolves each category against ITS OWN iterator from
        ``_CATEGORY_COMPLIANCE`` rather than against a single stage list.
        Categories do not all key by stage: the reads_from contract category
        keys by ``stage->upstream``, because a stage can read from several
        upstreams and be wrong about only one. Checking those keys against a
        set of bare stage names reports every one of them as a deleted stage.
        """
        stale: list[str] = []
        for category, entries in _baseline().items():
            self.assertIn(
                category,
                _CATEGORY_COMPLIANCE,
                f"baseline category {category!r} has no entry in "
                "_CATEGORY_COMPLIANCE, so its keys cannot be resolved. "
                "test_every_baselined_entry_is_still_a_violation reports this "
                "as the ratchet bypass it is; failing here first would only "
                "raise a confusing KeyError.",
            )
            iterate, _ = _CATEGORY_COMPLIANCE[category]
            known = {_stage_key(path, item.get("name")) for path, item in iterate()}
            stale.extend(f"{category}: {entry}" for entry in sorted(entries - known))
        self.assertEqual(
            stale,
            [],
            "baseline entries name stages that no longer exist — remove "
            "these lines from shipped_catalog_baseline.json:\n  " + "\n  ".join(stale),
        )

    def test_every_baselined_entry_is_still_a_violation(self) -> None:
        """A baselined stage that has since been fixed must be removed.

        The deleted-stage check above only catches a baseline entry whose
        file or stage disappeared. It says nothing about a stage that still
        exists but no longer breaks the rule it was grandfathered for — that
        entry is just as stale, and left alone the baseline can only shrink
        by deletion, never by the repair the ratchet exists to reward. This
        recomputes each category's own compliance predicate (the same one
        the live gate above uses, via ``_CATEGORY_COMPLIANCE``) against the
        stage the entry names, so the two checks cannot silently disagree.
        """
        unknown = sorted(set(_baseline()) - set(_CATEGORY_COMPLIANCE))
        self.assertEqual(
            unknown,
            [],
            "baseline declares categories with no compliance predicate: "
            f"{unknown}. Such a category is never recomputed here and is "
            "consulted by no live gate, so violations moved into it are "
            "grandfathered permanently — the ratchet can be bypassed simply "
            "by inventing a category name. Add the category to "
            "_CATEGORY_COMPLIANCE alongside the gate that enforces it, or "
            "delete it from shipped_catalog_baseline.json.",
        )

        stale: list[str] = []
        for category, entries in _baseline().items():
            iterate, is_compliant = _CATEGORY_COMPLIANCE[category]
            by_key = {_stage_key(path, stage.get("name")): stage for path, stage in iterate()}
            for entry in sorted(entries):
                stage = by_key.get(entry)
                if stage is not None and is_compliant(stage):
                    stale.append(f"{category}: {entry}")
        self.assertEqual(
            stale,
            [],
            "baseline entries no longer represent a violation — the stage "
            "was fixed but stays grandfathered, so the ratchet never forces "
            "its removal. Delete these lines from "
            "shipped_catalog_baseline.json:\n  " + "\n  ".join(stale),
        )


# A trigger-param guard inside stage text: `--check 'name=regex'`. A line that
# also carries `--top-level` checks a field of some other JSON document, not a
# trigger param, so it is excluded.
_STAGE_CHECK_RE = re.compile(r"--check '([A-Za-z_]\w*)=([^']*)'", re.ASCII)


def _stage_param_checks(path: Path) -> Iterator[tuple[str, str]]:
    """Yield (name, pattern) for every in-stage trigger-param check in *path*."""
    for line in path.read_text(encoding="utf-8").splitlines():
        if "--top-level" in line:
            continue
        yield from _STAGE_CHECK_RE.findall(line)


class TestStageChecksMatchEngineRules(unittest.TestCase):
    """An in-stage `check-params` pattern must equal the engine rule it repeats.

    The engine enforces `trigger.param_rules` at compile time; stages keep
    their own `check-params` calls as defence in depth. The two copies are
    hand-maintained text, so without this test one can be loosened while the
    other still reads as the boundary.
    """

    def test_stage_checks_equal_engine_rules(self) -> None:
        drift: list[str] = []
        compared = 0
        for path in _catalog_files():
            if _is_fragment(_load_raw(path)):
                continue
            rules: dict[str, set[str]] = {}
            for check in parse_workflow(path).trigger.rules.checks:
                rules.setdefault(check.name, set()).add(check.pattern)
            for name, pattern in _stage_param_checks(path):
                if name not in rules:
                    continue
                compared += 1
                if pattern not in rules[name]:
                    drift.append(f"{path.relative_to(REPO_ROOT)}: {name}")
        self.assertGreater(compared, 0, "no in-stage checks compared; the scan is broken")
        self.assertEqual(drift, [], "in-stage --check pattern differs from trigger.param_rules")

    def test_scan_skips_top_level_and_reads_trigger_checks(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.yaml"
            probe.write_text(
                "x --check 'a=[0-9]+' --check 'b=x'\ny --top-level --check 'limit=[0-9]+'\n",
                encoding="utf-8",
            )
            self.assertEqual(list(_stage_param_checks(probe)), [("a", "[0-9]+"), ("b", "x")])


# A bare `coverage <sub>` command: at line start or after a shell operator,
# optionally path-qualified (.venv/bin/coverage), and followed by a flag, a pipe,
# a redirect, an operator or end of line. A worktree's .venv may lack coverage
# and bare `coverage` resolves against PATH, so stages must run
# `./bin/py -m coverage` after `make cov-deps`. The follower requirement keeps
# prose such as "coverage json itself fails" out.
_BARE_COVERAGE_CMD_RE = re.compile(
    r"(?:^|&&|;|\|\|?)\s*(?:\S*/)?coverage (?:run|report|json|combine|html|erase|xml)"
    r"(?=\s*(?:$|-|\||[0-9]?>|&|;))"
)


def _bare_coverage_commands() -> list[str]:
    hits: list[str] = []
    for path, stage in _iter_stages():
        for line in str(stage.get("description") or "").splitlines():
            if _BARE_COVERAGE_CMD_RE.search(line):
                hits.append(f"{_stage_key(path, stage.get('name'))}: {line.strip()}")
    return hits


class TestCoverageRunsThroughBinPy(unittest.TestCase):
    """Stages must not run a bare `coverage` command.

    coverage-report and coverage-improve once ran `coverage report ... 2>/dev/null
    || true`: with coverage missing from .venv the error was discarded and the
    stage wrote a stub that read like "coverage unknown" instead of "not installed".
    """

    def test_no_stage_runs_bare_coverage(self) -> None:
        hits = _bare_coverage_commands()
        self.assertEqual(
            hits,
            [],
            "stages run a bare `coverage` command; use `make cov-deps` and then "
            "`./bin/py -m coverage ...`:\n  " + "\n  ".join(hits),
        )

    def test_pattern_matches_commands_not_prose(self) -> None:
        for cmd in (
            "coverage run -m unittest discover -q",
            "    coverage report --format=json -o out.json 2>/dev/null || true",
            "coverage erase",
            "coverage report || true",
            "coverage report 2>/dev/null || true",
            "coverage report | tail -5",
            "cd x && coverage run -m unittest",
            ".venv/bin/coverage report -m",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(_BARE_COVERAGE_CMD_RE.search(cmd))
        for prose in (
            "./bin/py -m coverage run -m unittest discover -q",
            "coverage json itself fails, still write the report",
            "`coverage report` reads whatever .coverage file is lying around",
            "If coverage report exits non-zero (threshold not met):",
            "Then run coverage report:",
            "- a coverage run takes about 8 minutes",
        ):
            with self.subTest(prose=prose):
                self.assertIsNone(_BARE_COVERAGE_CMD_RE.search(prose))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
