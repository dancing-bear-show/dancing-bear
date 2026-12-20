"""Shared helpers for the shipped-catalog contract tests: catalog iteration, baseline loading, commit predicates.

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

import json
import re
from collections.abc import Iterator
from pathlib import Path

import yaml

from workflow.models import WorkflowDefinition
from workflow.parser import parse_workflow

__all__ = [
    "REPO_ROOT",
    "_CATEGORY_COMPLIANCE",
    "_CONTRACT_DESCRIPTION_CHARS",
    "_REQUIRED_PARAM_SAMPLES",
    "_baseline",
    "_catalog_files",
    "_commits",
    "_has_short_description",
    "_has_unnegated_commit_instruction",
    "_has_validation_block",
    "_is_fragment",
    "_iter_isolated_stages",
    "_iter_stages",
    "_iter_validate_stages",
    "_load_raw",
    "_missing_stage_references",
    "_required_blank_params",
    "_sample_params",
    "_stage_key",
]

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / "workflows"
BASELINE_PATH = Path(__file__).resolve().parent / "shipped_catalog_baseline.json"

# The ONLY keys in the baseline that are not violation categories. Kept as an
# explicit allowlist rather than an `_`-prefix rule: a prefix rule lets any
# category be exempted from every gate by renaming it, which is the ratchet
# bypass this file exists to prevent.
_BASELINE_METADATA_KEYS = frozenset({"_comment", "_generated_from"})

# Stage kinds whose prompt appends a generic findings-array block.
# See workflow/dispatch.py's _validate(): it renders the description under
# ## Task, then the validation block's strategy/criteria/domain_rules, then a
# generic findings instruction. A validate stage that keeps a long or exact
# output contract in description competes with that block.
_FINDINGS_BLOCK_KINDS = frozenset({"validate"})

# A description longer than this, on a findings-block kind, is treated
# as a real contract rather than a one-line directive. The threshold is
# deliberately generous: the point is to catch stages carrying a multi-step
# protocol, not to police wording.
_CONTRACT_DESCRIPTION_CHARS = 600

# Affirmative commit instructions used by shipped isolated stages: an
# imperative "commit ... (before) finish/done" (matching "COMMIT BEFORE
# FINISHING", "Commit your edits before you finish", etc.) or a literal
# `git commit` invocation. Merely containing the substring "commit" is not
# enough — a stage can mention committing only to forbid it (see
# _NEGATIVE_COMMIT_RE below), which must not satisfy this check.
#
# Matching this pattern is necessary but NOT sufficient: the pattern starts
# at the "commit" token and so cannot see a negator in front of it, which
# means "Do not commit before you finish" matches it just as readily as
# "COMMIT BEFORE FINISHING". Every use must go through
# _has_unnegated_commit_instruction() below, which re-checks the lead-in.
_AFFIRMATIVE_COMMIT_RE = re.compile(
    r"commit\b[^.]{0,80}\bfinish|\bgit\s+commit\b", re.IGNORECASE | re.DOTALL
)

# A negator immediately in front of a commit instruction, which inverts it.
# Anchored with \Z so it matches only at the very END of the text preceding a
# candidate match — i.e. the words that actually govern THAT occurrence.
#
# Scoping this to the lead-in rather than scanning the whole description is
# the point. A correct description routinely contains a nearby prohibition
# that governs something else: "commit your work before you finish; never
# `git add -A`" forbids a staging shortcut, not the commit, and
# qwen-local-handler.yaml's impl-heartbeat tells the agent to commit and then
# to "skip the commit entirely" on its no-change route. A whole-description
# negative scan would reject both of those real, shipped stages.
#
# The negator list covers prohibitions phrased as avoidance or omission as well
# as plain negation: "avoid git commit", "skip the commit", "refrain from
# committing", "commit nothing; stash rather than commit". Each is a lead-in
# that, left out, would let an explicit opt-out satisfy the gate by containing
# the literal `git commit` or "commit ... finish".
#
# Erring broad is the safe direction. A missed negator is SILENT — the gate
# reads as satisfied while the edits are lost at merge. A spurious one is LOUD
# — the gate fails naming the stage, and the author rewords. Double negatives
# ("do not finish without a `git commit`") land on the loud side for that
# reason, and are best rewritten as the plain imperative anyway.
_NEGATORS = (
    r"never|nor"
    r"|do\s+not|does\s+not|don['’]t|doesn['’]t"
    r"|must\s+not|mustn['’]t|should\s+not|shouldn['’]t"
    r"|will\s+not|won['’]t|may\s+not|need\s+not|needn['’]t"
    r"|cannot|can\s+not|can['’]t|without"
    r"|avoid(?:ing)?|skip(?:ping)?|refrain(?:ing)?\s+from"
    r"|omit(?:ting)?|forgo(?:ing)?|instead\s+of|rather\s+than"
    r"|no\s+need\s+to|not\s+(?:allowed|permitted)\s+to"
    r"|(?:forbidden|prohibited)\s+(?:to|from)"
)

# Words that start a new clause, and so end the reach of a negator before
# them: "never `git add -A` — and commit them before you finish" forbids the
# staging shortcut, not the commit. Em and en dashes are excluded from the
# filler for the same reason.
_CLAUSE_BREAK = r"\b(?:and|then|but|or|so)\b"

# The optional filler permits a short object between the negator and the verb
# ("do not EVER commit", "must not, under any circumstances, commit", "skip
# the commit") without reaching back across a sentence or clause boundary to
# borrow an unrelated negator.
#
# Bare "no" and "not" get NO filler: they negate only when directly adjacent
# ("no `git commit`", "not commit"). Given filler they would swallow ordinary
# conditions such as "if there are no failures, commit before you finish".
_NEGATED_LEADIN_RE = re.compile(
    rf"\b(?:{_NEGATORS})\b(?:(?!{_CLAUSE_BREAK})[^.;:\n–—]){{0,30}}\Z"
    r"|\bno(?:t)?\s+[`'\"]?\Z",
    re.IGNORECASE,
)


def _has_unnegated_commit_instruction(description: str) -> bool:
    """Return True if the text gives at least one commit instruction that stands.

    ``_AFFIRMATIVE_COMMIT_RE`` begins at the "commit" token, so on its own it
    cannot tell "COMMIT BEFORE FINISHING" from "Do not commit before you
    finish" — both contain the same span. This re-reads the text immediately
    preceding each match and discards the ones a negator inverts.

    It requires only ONE surviving instruction rather than demanding all be
    clean, because a description that says "commit before you finish" and
    later carves out "on route (a), skip the commit entirely" is correct: it
    instructs the agent to commit in the case where there is anything to
    commit. Demanding every occurrence be un-negated would reject that.
    """
    for match in _AFFIRMATIVE_COMMIT_RE.finditer(description):
        if not _NEGATED_LEADIN_RE.search(description[: match.start()]):
            return True
    return False


# Roles whose whole purpose is producing edits. For these the commit opt-out
# below is NOT available: their work reaches the branch only as commits, so
# "do not commit" in an isolated stage means the edits are silently discarded
# at merge, which is the defect the gate exists to catch rather than an
# exemption from it.
_CODE_WRITING_ROLES = frozenset(
    {"code-writer", "code-writer-opus", "tester", "tester-opus", "ci-fixer"}
)

# An explicit opt-out: the stage is isolated but must not commit (e.g. a
# read-only review stage that would corrupt a shared tree if it did). This is
# a legitimate pattern, not the violation the gate exists to catch.
_NEGATIVE_COMMIT_RE = re.compile(r"(never|do not|don't|must not)\s+commit", re.IGNORECASE)


# Sample values for trigger params that are ``required`` but ship with a blank
# default, keyed by (workflow path relative to the repo root, param name).
# compile_workflow rejects a blank required param, so the compile gate below
# must supply one; a required param with a non-blank default needs no entry,
# since its default already has to satisfy its own rule at parse time. Each
# sample is checked against the param's real rules by compiling with it.
# test_required_blank_params_have_samples fails on a missing entry AND on a
# stale one, so this table cannot silently fall out of step with the catalog.
_CLI_EXPANSION_BUILD = "workflows/code/cli-expansion-build.yaml"
_SCAFFOLD_IMPL = "workflows/code/scaffold-impl.yaml"
_FILL_FORM = "workflows/forms/fill-form.yaml"
_NEW_FORM_SPEC = "workflows/forms/new-form-spec.yaml"
_TEMPLATE_DRIFT = "workflows/forms/template-drift.yaml"
_PREP_FILL = "workflows/forms/prep-fill.yaml"
_SAMPLE_SPEC = "/data/forms/spec.yaml"
_SAMPLE_FILL = "/data/forms/fill.yaml"

_REQUIRED_PARAM_SAMPLES: dict[tuple[str, str], str] = {
    (_CLI_EXPANSION_BUILD, "feature"): "gcal-parity",
    (_CLI_EXPANSION_BUILD, "source_root"): "src/calendars/",
    (_CLI_EXPANSION_BUILD, "test_path"): "tests/calendars_tests/",
    ("workflows/code/review-fix-threads.yaml", "pr_number"): "391",
    (_FILL_FORM, "fill_file"): _SAMPLE_FILL,
    (_FILL_FORM, "out_pdf"): "/data/forms/out.pdf",
    (_NEW_FORM_SPEC, "template"): "/data/forms/blank.pdf",
    (_NEW_FORM_SPEC, "spec_out"): _SAMPLE_SPEC,
    (_NEW_FORM_SPEC, "form_id"): "example-form",
    (_PREP_FILL, "spec"): _SAMPLE_SPEC,
    (_PREP_FILL, "fill_out"): _SAMPLE_FILL,
    (_TEMPLATE_DRIFT, "spec"): _SAMPLE_SPEC,
    (_TEMPLATE_DRIFT, "new_template"): "/data/forms/new.pdf",
    ("workflows/code/optimize-code.yaml", "domain_slug"): "src-mail",
    (_SCAFFOLD_IMPL, "task"): "add a widget module",
    (_SCAFFOLD_IMPL, "source_root"): "src/widget",
    (_SCAFFOLD_IMPL, "test_path"): "tests/widget_tests",
    ("workflows/telemetry/find-session.yaml", "query"): "telemetry chart",
    ("workflows/workflow-dev/adversarial-validation.yaml", "mode"): "code_change",
    ("workflows/workflow-dev/skill-to-workflow.yaml", "skill_name"): "ci-debug",
}


def _catalog_files() -> list[Path]:
    """Return every workflow YAML shipped in the repo, sorted for stable output."""
    return sorted(WORKFLOWS_DIR.rglob("*.yaml"))


def _required_blank_params(defn: WorkflowDefinition) -> set[str]:
    """Required trigger params whose declared default is blank (needs a sample)."""
    params = defn.trigger.params or {}
    return {name for name in defn.trigger.rules.required if not params.get(name, "").strip()}


def _sample_params(path: Path, defn: WorkflowDefinition) -> dict[str, str]:
    """The sample overrides the compile gate passes for *path*'s blank required params."""
    rel = str(path.relative_to(REPO_ROOT))
    return {
        name: _REQUIRED_PARAM_SAMPLES[(rel, name)]
        for name in _required_blank_params(defn)
        if (rel, name) in _REQUIRED_PARAM_SAMPLES
    }


def _baseline() -> dict[str, set[str]]:
    """Load the grandfathered-violations baseline as sets of ``file::stage`` keys.

    The gate below was added long after the catalog it checks, so a strict
    pass would have demanded cleaning up every pre-existing violation before
    anything could land. Instead these are recorded once and the test blocks
    only NEW violations — the same ratchet the repo already uses for mypy
    (typecheck-baseline.json and its legacy_files).

    No count is quoted here on purpose: an earlier revision said 79, which
    went stale the moment a fourth category was added. The authoritative
    per-category numbers are the ceilings in
    ``TestBaselineDoesNotRot.test_baseline_never_grows``, and the file itself.
    """
    raw = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))

    # Metadata keys are an explicit allowlist, not "anything starting with _".
    # Treating every underscore key as metadata means a category renamed
    # `_ignored` disappears from the live gates AND from both rot checks, so
    # its entries are grandfathered permanently — the ratchet bypassed by a
    # rename. An unexpected underscore key is therefore an error, not a hint.
    unknown_meta = sorted(k for k in raw if k.startswith("_") and k not in _BASELINE_METADATA_KEYS)
    if unknown_meta:
        raise AssertionError(
            f"unrecognised underscore-prefixed baseline keys: {unknown_meta}. "
            "Only "
            f"{sorted(_BASELINE_METADATA_KEYS)} are metadata; any other "
            "underscore key would silently exempt its entries from every "
            "gate. Add it to _BASELINE_METADATA_KEYS if it really is "
            "metadata, or rename it to a real category."
        )

    categories = {k: v for k, v in raw.items() if k not in _BASELINE_METADATA_KEYS}

    # Fail on a malformed category rather than skipping it. An
    # ``isinstance(value, list)`` filter here would silently drop any category
    # whose value is not a list, and a dropped category is consulted by no
    # gate and by no rot check — so a malformed or newly added one bypasses
    # the whole ratchet while every test stays green. Underscore-prefixed keys
    # are metadata and are excluded above by design.
    malformed = sorted(k for k, v in categories.items() if not isinstance(v, list))
    if malformed:
        raise AssertionError(
            f"baseline categories are not lists: {malformed}. A non-list "
            "category is silently ignored by every gate, which makes the "
            "ratchet bypassable. Fix the shape in "
            f"{BASELINE_PATH.name} (metadata keys must start with '_')."
        )
    return {key: set(value) for key, value in categories.items()}


def _stage_key(path: Path, stage_name: object) -> str:
    """Build the ``<repo-relative file>::<stage>`` key used by the baseline."""
    return f"{path.relative_to(REPO_ROOT)}::{stage_name}"


def _iter_stages() -> Iterator[tuple[Path, dict]]:
    """Yield every ``(workflow path, stage dict)`` pair in the catalog."""
    for path in _catalog_files():
        for stage in _load_raw(path).get("stages") or []:
            if isinstance(stage, dict):
                yield path, stage


def _iter_isolated_stages() -> Iterator[tuple[Path, dict]]:
    """Yield only the stages that declare ``isolation: worktree``."""
    for path, stage in _iter_stages():
        agent = stage.get("agent") or {}
        if isinstance(agent, dict) and agent.get("isolation") == "worktree":
            yield path, stage


def _iter_validate_stages() -> Iterator[tuple[Path, dict]]:
    """Yield only the stages whose kind appends the generic findings-array block."""
    for path, stage in _iter_stages():
        if stage.get("kind") in _FINDINGS_BLOCK_KINDS:
            yield path, stage


def _self_contained_workflows() -> Iterator[tuple[Path, list[dict], set[object]]]:
    """Yield ``(path, stages, stage names)`` for workflows with no ``include:``.

    Files with an ``include:`` block are skipped: a fragment injects prefixed
    stages that a local reference may legitimately name, and those stages are
    not visible in the raw YAML.
    """
    for path in _catalog_files():
        raw = _load_raw(path)
        stages = [s for s in (raw.get("stages") or []) if isinstance(s, dict)]
        if not stages or raw.get("include"):
            continue
        yield path, stages, {s.get("name") for s in stages}


def _missing_stage_references(field: str) -> list[str]:
    """Return ``stage -> field -> target`` references naming no real stage.

    Shared by the depends_on and reads_from checks, which differ only in the
    field they read.
    """
    return [
        f"{_stage_key(path, stage.get('name'))} {field} -> '{target}' (no such stage)"
        for path, stages, names in _self_contained_workflows()
        for stage in stages
        for target in stage.get(field) or []
        if target not in names
    ]


def _load_raw(path: Path) -> dict:
    """Parse a workflow YAML to a plain dict without running the workflow parser."""
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _is_fragment(raw: dict) -> bool:
    """Return True for include-only fragments, which cannot stand alone."""
    return bool(raw.get("fragment"))


def _instructs_commit(description: str) -> bool:
    """Return True if an isolated stage's description satisfies the commit gate.

    A stage passes either by giving an affirmative commit instruction (an
    imperative "commit ... finish" or a literal `git commit`) or by
    explicitly declaring it must never commit — a legitimate opt-out for a
    read-only isolated stage. The substring "commit" alone proves neither:
    a stage can say "Never commit from this stage" and contain it while
    giving no instruction to commit at all.
    """
    return bool(
        _has_unnegated_commit_instruction(description) or _NEGATIVE_COMMIT_RE.search(description)
    )


def _iter_contract_warning_pairs() -> Iterator[tuple[Path, dict]]:
    """Yield one synthetic ``(path, stage-like dict)`` per reads_from pair.

    Shaped to match the other iterators so ``TestBaselineDoesNotRot`` can key
    it with ``_stage_key`` unchanged: ``name`` is ``stage->upstream``, which
    is the granularity a contract warning actually has (a stage can read from
    several upstreams and be wrong about only one). ``declares_outputs`` is
    what the predicate below reads.
    """
    for path in _catalog_files():
        if _is_fragment(_load_raw(path)):
            continue
        # Must go through parse_workflow, not the raw YAML: a workflow with an
        # `include:` gets its stages from a fragment, so a raw read sees none
        # of them and the pair keys silently come back empty. The live gate
        # uses the parser, so this must too or the two cannot agree.
        defn = parse_workflow(path)
        by_name = {s.name: s for s in defn.stages}
        for stage in defn.stages:
            for upstream_name in stage.reads_from:
                upstream = by_name.get(upstream_name)
                if upstream is None:
                    # A dangling reads_from is a different gate's finding.
                    continue
                yield (
                    path,
                    {
                        "name": f"{stage.name}->{upstream_name}",
                        "declares_outputs": bool(upstream.writes_to),
                    },
                )


def _upstream_declares_outputs(pair: dict) -> bool:
    """Return True when the upstream of this reads_from pair has writes_to.

    The positive form of ``test_no_new_reads_from_contract_warnings``: a pair
    is compliant once its upstream declares outputs, so a baseline entry for
    a repaired pair is reported as stale.
    """
    return bool(pair.get("declares_outputs"))


def _has_validation_block(stage: dict) -> bool:
    """Return True if a kind:validate stage declares validation.criteria.

    The positive form of the check in
    ``test_validate_stages_declare_a_validation_block`` — used both there and
    by the baseline-rot check below so the two can never disagree about what
    counts as compliant.
    """
    validation = stage.get("validation")
    return bool(isinstance(validation, dict) and validation.get("criteria"))


def _has_short_description(stage: dict) -> bool:
    """Return True if a kind:validate stage's description is within budget.

    The positive form of the check in
    ``test_long_contracts_do_not_live_on_validate_stages``.
    """
    return len(str(stage.get("description") or "")) <= _CONTRACT_DESCRIPTION_CHARS


def _commits(stage: dict) -> bool:
    """Return True if an isolated stage's description satisfies the commit gate.

    The positive form of the check in
    ``test_isolated_stages_mention_committing``.

    The negative opt-out ("never commit from this stage") is honoured only
    for roles that do not write code. A `code-writer` or `tester` in a
    worktree produces edits that reach the branch ONLY as commits, so
    declaring that it must not commit does not make the stage safe — it
    guarantees the work is lost at merge while the gate reads as satisfied.
    Those roles must give an affirmative commit instruction; only a
    read-only role (a `critic` reviewing a tree, say) may opt out.
    """
    description = str(stage.get("description") or "")
    agent = stage.get("agent") or {}
    role = agent.get("role") if isinstance(agent, dict) else None
    if role in _CODE_WRITING_ROLES:
        return _has_unnegated_commit_instruction(description)
    return _instructs_commit(description)


# Maps each baseline category to the predicate that decides whether a stage
# is currently COMPLIANT with the rule it was grandfathered against. Shared
# by the live gates above and TestBaselineDoesNotRot below: if these ever
# drift from what a gate actually checks, the baseline-rot test and the gate
# it mirrors can silently disagree.
_CATEGORY_COMPLIANCE: dict[str, tuple] = {
    "validate_stage_missing_validation_block": (_iter_validate_stages, _has_validation_block),
    "validate_stage_long_description": (_iter_validate_stages, _has_short_description),
    "isolated_stage_without_commit": (_iter_isolated_stages, _commits),
    "reads_from_upstream_without_writes_to": (
        _iter_contract_warning_pairs,
        _upstream_declares_outputs,
    ),
}
