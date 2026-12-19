"""Offline deterministic check registry — staleness, index drift, CLAUDE.md contradiction overlap, schema conformance, and referential integrity.

Exit-code mapping (load-bearing for CI and hook consumers, enforced by the
CLI layer from these results): 0 when clean, 1 when only warn/info-severity
findings are present, 2 when any error-severity finding exists.
"""

from __future__ import annotations

from pathlib import Path

from memory.check_types import Check, CheckResult, _CheckContext
from memory.checks_index import (
    _check_contradiction_topic_overlap,
    _check_index_dangling,
    _check_index_duplicate_entry,
    _check_index_duplicate_section,
    _check_index_hook_drift,
    _check_index_orphan,
    _check_staleness,
)
from memory.checks_refs import (
    _check_ref_broken_wikilink,
    _check_ref_dead_cli,
    _check_ref_dead_path,
    _check_stale_superseded_pr,
)
from memory.checks_schema import (
    _check_schema_ambiguous,
    _check_schema_flat_dialect,
    _check_schema_missing_type,
    _check_schema_name_slug_mismatch,
    _check_schema_no_frontmatter,
    _check_schema_unknown_key,
    _check_schema_unparseable,
)
from memory.fixers import _FIXERS
from memory.models import MemoryStore

__all__ = ["CHECK_REGISTRY", "DEFAULT_CHECKS", "run_checks"]

_DEFAULT_CLAUDE_MD_GLOBS = ("CLAUDE.md", ".llm/*.md")


CHECK_REGISTRY: dict[str, Check] = {
    "staleness": _check_staleness,
    "index-orphan": _check_index_orphan,
    "index-dangling": _check_index_dangling,
    "index-duplicate-entry": _check_index_duplicate_entry,
    "index-duplicate-section": _check_index_duplicate_section,
    "index-hook-drift": _check_index_hook_drift,
    "contradiction-topic-overlap": _check_contradiction_topic_overlap,
    "schema-no-frontmatter": _check_schema_no_frontmatter,
    "schema-unparseable": _check_schema_unparseable,
    "schema-missing-type": _check_schema_missing_type,
    "schema-ambiguous": _check_schema_ambiguous,
    "schema-flat-dialect": _check_schema_flat_dialect,
    "schema-unknown-key": _check_schema_unknown_key,
    "schema-name-slug-mismatch": _check_schema_name_slug_mismatch,
    "ref-broken-wikilink": _check_ref_broken_wikilink,
    "ref-dead-path": _check_ref_dead_path,
    "ref-dead-cli": _check_ref_dead_cli,
    "stale-superseded-pr": _check_stale_superseded_pr,
}

# Checks run when the caller names none. stale-superseded-pr calls GitHub, so
# it runs only when requested by id — the default catalog stays offline.
_NETWORK_CHECKS = frozenset({"stale-superseded-pr"})
DEFAULT_CHECKS: tuple[str, ...] = tuple(c for c in CHECK_REGISTRY if c not in _NETWORK_CHECKS)


def _default_claude_md_paths(repo: Path | None, *, cwd_default: bool = True) -> tuple[Path, ...]:
    if repo is None and not cwd_default:
        return ()
    base = repo or Path.cwd()
    paths: list[Path] = []
    for pattern in _DEFAULT_CLAUDE_MD_GLOBS:
        if "*" in pattern:
            paths.extend(sorted(base.glob(pattern)))
        else:
            candidate = base / pattern
            if candidate.is_file():
                paths.append(candidate)
    return tuple(paths)


def _resolve_repo_path(store: MemoryStore, repo: str | Path | None) -> Path | None:
    """Explicit repo wins; else the store's own inferred repo; else None."""
    if repo is not None:
        return Path(repo)
    return Path(store.inferred_repo) if store.inferred_repo else None


def run_checks(
    store: MemoryStore,
    *,
    checks: tuple[str, ...] | None = None,
    repo: str | Path | None = None,
    claude_md: tuple[str, ...] = (),
    fix: bool = False,
    dry_run: bool = False,
    cwd_default: bool = True,
) -> tuple[CheckResult, ...]:
    """Dispatch each selected check from CHECK_REGISTRY and return flattened findings.

    checks=None runs DEFAULT_CHECKS (every offline check). When fix=True, applies only the
    repairs marked fixable (index orphan/dangling/duplicate-section,
    schema-missing-type inference, schema-no-frontmatter archival) — a .bak
    of any modified file is written first (a symlinked .bak is replaced, never
    written through), every rewrite is atomic (temp file + rename), archival
    never overwrites an earlier _archive/ entry (it appends .<n> to the stem),
    and a file with an unterminated frontmatter block is left alone and not
    reported fixable. Never
    rewrites an index hook line, and never edits CLAUDE.md under any flag.
    Returns an empty tuple for a clean store, never None; a check that
    raises surfaces as an error-severity CheckResult rather than silently
    reducing the finding count.

    dry_run=True with fix=True reports findings (fixable ones are flagged) but
    writes nothing. cwd_default=False stops a store with no known repo from
    inheriting the current directory's CLAUDE.md files (multi-store scans).
    """
    selected = checks if checks is not None else DEFAULT_CHECKS
    unknown = set(selected) - set(CHECK_REGISTRY.keys())
    if unknown:
        raise ValueError(f"unknown check id(s): {', '.join(sorted(unknown))}")

    repo_path = _resolve_repo_path(store, repo)
    claude_md_paths = (
        tuple(Path(p) for p in claude_md)
        if claude_md
        else _default_claude_md_paths(repo_path, cwd_default=cwd_default)
    )
    ctx = _CheckContext(repo=repo_path, claude_md_paths=claude_md_paths, fix=fix)

    findings: list[CheckResult] = []
    for check_id in selected:
        check_fn = CHECK_REGISTRY[check_id]
        try:
            findings.extend(check_fn(store, ctx))
        except Exception as exc:  # NOSONAR - a check failure must surface, never vanish
            findings.append(
                CheckResult(
                    check_id=check_id,
                    severity="error",
                    target=store.project_slug,
                    message=f"check '{check_id}' raised: {exc}",
                    fixable=False,
                )
            )

    if fix and not dry_run:
        results_tuple = tuple(findings)
        for check_id, fixer in _FIXERS.items():
            if check_id in selected:
                fixer(store, results_tuple)

    return tuple(findings)
