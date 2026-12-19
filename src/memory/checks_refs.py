"""Referential-integrity checks for the memory catalog.

Broken wikilinks, dead repo paths and CLIs, and project memories that cite
closed or merged PRs.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path

from core.gitutil import git_toplevel
from core.process import run_binary
from memory.check_types import CheckResult, _CheckContext
from memory.models import MemoryStore, MemoryType
from memory.parser import normalize_slug


def _check_ref_broken_wikilink(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    known_slugs = {normalize_slug(m.slug) for m in store.memories}
    results = []
    for m in store.memories:
        for link in m.wikilinks:
            if link not in known_slugs:
                results.append(
                    CheckResult(
                        check_id="ref-broken-wikilink",
                        severity="warn",
                        target=m.slug,
                        message=f"[[{link}]] in '{m.slug}.md' does not resolve to any known memory",
                        fixable=False,
                    )
                )
    return tuple(results)


_DEAD_PATH_PREFIXES = ("src/", ".llm/", "workflows/")
# Repo-relative mentions only: the lookbehind keeps "out/src/x" or
# "/abs/workflows/y" from being read as a path under the repo root.
_PATH_MENTION_RE = re.compile(r"(?<![\w./-])(?:src|\.llm|workflows)/[A-Za-z0-9_./-]+")
_CLI_MENTION_RE = re.compile(r"\./bin/([A-Za-z0-9_-]+)")


def _check_ref_dead_path(store: MemoryStore, ctx: _CheckContext) -> tuple[CheckResult, ...]:
    # A repo that does not exist (deleted project, worktree slug decoded to a
    # garbled path) cannot tell us which paths are dead; skip rather than flag all.
    if ctx.repo is None or not ctx.repo.is_dir():
        return ()
    results = []
    for m in store.memories:
        for match in _PATH_MENTION_RE.findall(m.body):
            if not match.startswith(_DEAD_PATH_PREFIXES):
                continue
            if not (ctx.repo / match).exists():
                results.append(
                    CheckResult(
                        check_id="ref-dead-path",
                        severity="warn",
                        target=m.slug,
                        message=f"'{m.slug}.md' references path '{match}' which no longer exists under {ctx.repo}",
                        fixable=False,
                    )
                )
    return tuple(results)


def _resolve_repo_root(
    repo: Path | None, marker: str, *, allow_toplevel_fallback: bool = True
) -> Path | None:
    """Repo root containing ``marker``: ``repo`` itself, else the git toplevel.

    ``repo`` for worktree slugs decodes to a non-existent garbled path (e.g.
    /Users/name/code/repo--claude-worktrees-<name>), so fall back to the git
    toplevel rather than Path.cwd(), which only works from the repo root.
    Callers that execute something under the root pass
    ``allow_toplevel_fallback=False`` so the cwd's checkout is never trusted.
    """
    if repo is not None and (repo / marker).exists():
        return repo
    if not allow_toplevel_fallback:
        return None
    top = git_toplevel()
    if top is not None and (top / marker).exists():
        return top
    return None


def _check_ref_dead_cli(store: MemoryStore, ctx: _CheckContext) -> tuple[CheckResult, ...]:
    if ctx.repo is None:
        return ()
    root = _resolve_repo_root(ctx.repo, "bin")
    if root is None:
        return ()
    bin_dir = root / "bin"
    results = []
    for m in store.memories:
        for cli_name in _CLI_MENTION_RE.findall(m.body):
            if not (bin_dir / cli_name).exists():
                results.append(
                    CheckResult(
                        check_id="ref-dead-cli",
                        severity="warn",
                        target=m.slug,
                        message=f"'{m.slug}.md' references './bin/{cli_name}' which does not exist",
                        fixable=False,
                    )
                )
    return tuple(results)


# Require explicit PR context — bare "#NNN" matches issues, step numbers, etc.
_PR_NUMBER_RE = re.compile(r"(?:PR\s*#|pull/)(\d+)")


_GITHUB_CALL_TIMEOUT_SECONDS = 30


def _default_github_caller(github_bin: Path, pr_number: int) -> dict:
    """Call ``github_bin pr view`` for one PR number; return parsed JSON.

    A timeout or unrunnable binary yields empty stdout, so ``json.loads``
    raises and the caller (``_pr_state``) treats the lookup as failed.
    """
    result = run_binary(
        [str(github_bin), "pr", "view", "--pr", str(pr_number), "--fields", "state"],
        cwd=github_bin.parent.parent,
        timeout=_GITHUB_CALL_TIMEOUT_SECONDS,
    )
    return json.loads(result.stdout)


def _pr_state(caller: Callable[[int], dict], pr_num: int) -> str:
    """Upper-cased PR state, or "" when the lookup fails or returns a non-object."""
    try:
        data = caller(pr_num)
    except Exception:  # nosec B110 - network failure must not abort the other PR lookups
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("state") or "").upper()


def _check_stale_superseded_pr(
    store: MemoryStore,
    ctx: _CheckContext,
    *,
    github_caller: Callable[[int], dict] | None = None,
) -> tuple[CheckResult, ...]:
    """Scan project memories for PR references and flag closed/merged PRs.

    Skips silently if bin/github cannot be found under the explicit/inferred
    repo (the cwd's git toplevel is never used: the script is executed), or the call fails or returns a non-object — network may be
    unavailable in offline contexts. Only runs on PROJECT memories.
    """
    caller = github_caller
    if caller is None:
        root = _resolve_repo_root(ctx.repo, "bin/github", allow_toplevel_fallback=False)
        if root is None:
            return ()
        caller = partial(_default_github_caller, root / "bin" / "github")

    results = []
    for m in store.memories:
        if m.frontmatter.type != MemoryType.PROJECT:
            continue
        pr_numbers = {int(n) for n in _PR_NUMBER_RE.findall(m.body)}
        for pr_num in sorted(pr_numbers):
            state = _pr_state(caller, pr_num)
            if state in ("CLOSED", "MERGED"):
                results.append(
                    CheckResult(
                        check_id="stale-superseded-pr",
                        severity="warn",
                        target=m.slug,
                        message=f"project memory references closed/merged PR #{pr_num} (state: {state.lower()})",
                        fixable=False,
                    )
                )
    return tuple(results)
