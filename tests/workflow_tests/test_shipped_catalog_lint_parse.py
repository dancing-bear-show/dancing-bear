"""Every shipped workflow lints clean, parses, compiles and declares coherent stages.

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

import unittest

from tests.workflow_tests.shipped_catalog_helpers import (
    _REQUIRED_PARAM_SAMPLES,
    REPO_ROOT,
    _baseline,
    _catalog_files,
    _is_fragment,
    _load_raw,
    _missing_stage_references,
    _required_blank_params,
    _sample_params,
)
from workflow.compiler import compile_workflow, validate_dag_contracts
from workflow.linter import lint_workflow
from workflow.parser import parse_workflow


class TestShippedCatalogLints(unittest.TestCase):
    """Every shipped workflow must lint clean."""

    def test_catalog_is_non_empty(self) -> None:
        """Guard against the whole suite silently passing on an empty glob.

        Without this, a wrong WORKFLOWS_DIR would make every subtest below
        iterate zero files and report success — the same false-clean shape as
        a scanner that reports 0 issues because it scanned 0 files.
        """
        files = _catalog_files()
        self.assertGreater(
            len(files), 20, f"expected a populated catalog, found {len(files)} files"
        )

    def test_every_workflow_lints_without_errors(self) -> None:
        """No shipped workflow may have lint errors.

        Warnings are allowed (several are advisory, e.g. an unrecognised
        validates_output check name kept for forward compatibility); errors
        are not.
        """
        for path in _catalog_files():
            with self.subTest(workflow=str(path.relative_to(REPO_ROOT))):
                result = lint_workflow(path)
                messages = [
                    f"{e.stage or '<file>'}.{e.field or '<none>'}: {e.message}"
                    for e in result.errors
                ]
                self.assertTrue(
                    result.valid,
                    f"lint errors in {path.relative_to(REPO_ROOT)}:\n  " + "\n  ".join(messages),
                )


class TestShippedCatalogParses(unittest.TestCase):
    """Every non-fragment workflow must parse into a coherent DAG."""

    def test_non_fragments_parse_and_compile(self) -> None:
        """A runnable workflow must parse AND compile without raising.

        Parsing alone is too weak a gate to claim the catalog is sound: a
        definition can parse cleanly and still fail at ``compile_workflow``,
        which is the first thing a real run does. Compiling here costs a few
        milliseconds per file and is pure — it resolves refs and computes
        parallel groups, it does not execute anything — so the gate covers
        the whole static path a user hits before any agent is spawned.

        Verified by injecting a defect rather than assumed: replacing a real
        ``when:`` expression with an unparseable one fails this test with
        ``WorkflowCompileError`` while the parse-only gate stayed green.
        Note the failure has to come through ``spec.outputs`` or ``when`` —
        an unknown top-level key such as a bare ``template:`` is dropped by
        the parser and reaches no compile check at all, so it is not a
        defect this gate can see.
        """
        for path in _catalog_files():
            raw = _load_raw(path)
            if _is_fragment(raw):
                continue
            with self.subTest(workflow=str(path.relative_to(REPO_ROOT))):
                # parse_workflow raises WorkflowParseError and compile_workflow
                # raises WorkflowCompileError on a bad definition; letting
                # either propagate here is the assertion.
                defn = parse_workflow(path)
                self.assertTrue(
                    defn.stages,
                    f"{path.relative_to(REPO_ROOT)} parsed to zero stages",
                )
                manifest = compile_workflow(
                    defn,
                    project_root=REPO_ROOT,
                    trigger_params=_sample_params(path, defn),
                )
                self.assertEqual(
                    set(manifest.resolved_stages),
                    {s.name for s in defn.stages},
                    f"{path.relative_to(REPO_ROOT)}: compile dropped or "
                    "invented stages relative to the parsed definition",
                )
                # Every stage must land in a parallel group. A stage missing
                # from the schedule never runs, and the run still reports
                # success — the quietest possible failure.
                scheduled = {n for group in manifest.parallel_groups for n in group}
                self.assertEqual(
                    scheduled,
                    set(manifest.resolved_stages),
                    f"{path.relative_to(REPO_ROOT)}: stages resolved but "
                    "never scheduled into a parallel group",
                )

    def test_required_blank_params_have_samples(self) -> None:
        """Every required-but-blank-default param has a sample, and no sample is stale.

        Without a sample the compile gate above fails with "required but
        blank" — correct, but it reads as a broken workflow rather than a
        missing table entry. A stale entry (its param is no longer required,
        or now has a default) is reported too, so the table shrinks with the
        catalog instead of accumulating dead rows.
        """
        needed: set[tuple[str, str]] = set()
        for path in _catalog_files():
            if _is_fragment(_load_raw(path)):
                continue
            rel = str(path.relative_to(REPO_ROOT))
            needed |= {(rel, name) for name in _required_blank_params(parse_workflow(path))}
        self.assertEqual(
            sorted(needed - set(_REQUIRED_PARAM_SAMPLES)),
            [],
            "required trigger params with a blank default and no sample in "
            "_REQUIRED_PARAM_SAMPLES; add one that satisfies the param's rule",
        )
        self.assertEqual(
            sorted(set(_REQUIRED_PARAM_SAMPLES) - needed),
            [],
            "stale _REQUIRED_PARAM_SAMPLES entries: not a required param with a blank default",
        )

    def test_no_new_reads_from_contract_warnings(self) -> None:
        """A stage reading an upstream that declares no outputs gets nothing.

        ``compile_workflow`` does NOT run this check — ``validate_dag_contracts``
        is a separate function the CLI calls on its own, so the compile gate
        above passes a workflow whose ``reads_from`` names an upstream with no
        ``writes_to``. That stage's agent then receives an empty input and
        produces confident output from nothing, which is the quiet failure
        this catalog test exists to prevent.

        Ratcheted rather than strict: 9 such warnings ship today across 3
        files, so the gate blocks NEW ones and leaves those to be repaired on
        their own schedule. Key is ``file::stage->upstream``.
        """
        baselined = _baseline().get("reads_from_upstream_without_writes_to", set())
        new: list[str] = []
        for path in _catalog_files():
            raw = _load_raw(path)
            if _is_fragment(raw):
                continue
            defn = parse_workflow(path)
            rel = path.relative_to(REPO_ROOT)
            for warning in validate_dag_contracts(defn):
                key = f"{rel}::{warning.stage}->{warning.upstream}"
                if key not in baselined:
                    new.append(f"{key}: {warning.message}")
        self.assertEqual(
            new,
            [],
            "new reads_from contract warnings — the upstream stage declares "
            "no writes_to, so the downstream agent reads an empty input:\n  " + "\n  ".join(new),
        )

    def test_depends_on_references_a_real_stage(self) -> None:
        """A dangling depends_on silently drops a stage from the DAG."""
        dangling = _missing_stage_references("depends_on")
        self.assertEqual(
            dangling,
            [],
            "stages depend on names that are not stages in their workflow:\n  "
            + "\n  ".join(dangling),
        )

    def test_reads_from_references_a_real_stage(self) -> None:
        """reads_from naming a nonexistent stage yields an empty input."""
        dangling = _missing_stage_references("reads_from")
        self.assertEqual(
            dangling,
            [],
            "stages read from names that are not stages in their workflow:\n  "
            + "\n  ".join(dangling),
        )
