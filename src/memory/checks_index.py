"""Staleness, index-drift and CLAUDE.md-overlap checks for the memory catalog."""

from __future__ import annotations

import re
from pathlib import Path

from memory.check_types import CheckResult, _CheckContext
from memory.models import Memory, MemoryStore
from memory.parser import extract_anchors
from memory.staleness import DEFAULT_THRESHOLDS, stale_candidates


def _check_staleness(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    candidates = stale_candidates(store, thresholds=DEFAULT_THRESHOLDS)
    return tuple(
        CheckResult(
            check_id="staleness",
            severity=c.severity,
            target=c.slug,
            message=f"{c.memory_type.value} memory is {c.age_days}d old (threshold {c.threshold_days}d)"
            if c.threshold_days is not None
            else f"{c.memory_type.value} memory is {c.age_days}d old (no threshold)",
            fixable=False,
        )
        for c in candidates
        if c.is_stale
    )


def _check_index_orphan(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    indexed_targets = {e.target for e in store.index_entries}
    return tuple(
        CheckResult(
            check_id="index-orphan",
            severity="warn",
            target=m.slug,
            message=f"{m.slug}.md exists on disk with no MEMORY.md entry",
            fixable=True,
        )
        for m in store.memories
        if f"{m.slug}.md" not in indexed_targets
    )


def _check_index_dangling(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    memories_by_filename = {f"{m.slug}.md" for m in store.memories}
    return tuple(
        CheckResult(
            check_id="index-dangling",
            severity="warn",
            target=entry.target,
            message=f"MEMORY.md entry '{entry.target}' has no corresponding file",
            fixable=True,
        )
        for entry in store.index_entries
        if entry.target not in memories_by_filename
    )


def _check_index_duplicate_entry(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    seen: set[str] = set()
    results = []
    for entry in store.index_entries:
        if entry.target in seen:
            results.append(
                CheckResult(
                    check_id="index-duplicate-entry",
                    severity="warn",
                    target=entry.target,
                    message=f"'{entry.target}' is listed more than once in MEMORY.md",
                    fixable=False,
                )
            )
        seen.add(entry.target)
    return tuple(results)


def _check_index_duplicate_section(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    """Detect a '## ' header line that occurs more than once in MEMORY.md.

    Must count HEADER LINE occurrences, not how many index_entries share a
    section name — every section with 2+ entries shares that name across
    all its entries, which would make this check fire on any normal section,
    not just a genuinely repeated header. Re-scans the raw file directly
    (mirroring index.py's own _SECTION_RE) rather than relying on
    store.index_entries, which does not distinguish "many entries under one
    header" from "entries split across two occurrences of the same header".
    """
    if not store.index_path:
        return ()
    path = Path(store.index_path)
    if not path.exists():
        return ()

    header_counts: dict[str, int] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            match = re.match(r"^## (.+)$", line.rstrip("\n"))
            if match:
                name = match.group(1).strip().casefold()
                header_counts[name] = header_counts.get(name, 0) + 1

    duplicated = {name for name, count in header_counts.items() if count > 1}
    return tuple(
        CheckResult(
            check_id="index-duplicate-section",
            severity="warn",
            target=store.index_path or "MEMORY.md",
            message=f"section '## {section}' appears more than once in MEMORY.md",
            fixable=True,
        )
        for section in sorted(duplicated)
    )


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _check_index_hook_drift(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    by_target = {e.target: e for e in store.index_entries}
    results = []
    for memory in store.memories:
        entry = by_target.get(f"{memory.slug}.md")
        if entry is None or not memory.frontmatter.description:
            continue
        hook_tokens = _tokenize(entry.hook)
        desc_tokens = _tokenize(memory.frontmatter.description)
        if not hook_tokens or not desc_tokens:
            continue
        overlap = hook_tokens & desc_tokens
        if not overlap:
            results.append(
                CheckResult(
                    check_id="index-hook-drift",
                    severity="info",
                    target=memory.slug,
                    message=f"index hook for '{memory.slug}' shares no tokens with its description",
                    fixable=False,
                    detail=f"hook={entry.hook!r} description={memory.frontmatter.description!r}",
                )
            )
    return tuple(results)


def _load_claude_md_texts(ctx: _CheckContext) -> dict[Path, str]:
    texts: dict[Path, str] = {}
    for path in ctx.claude_md_paths:
        if path.is_file():
            texts[path] = path.read_text(encoding="utf-8", errors="ignore")
    return texts


def _check_contradiction_topic_overlap(
    store: MemoryStore, ctx: _CheckContext
) -> tuple[CheckResult, ...]:
    """Mechanical anchor co-mention check. NOT semantic contradiction detection,
    makes no LLM call, and never edits CLAUDE.md. CLAUDE.md wins in any conflict.
    """
    claude_texts = _load_claude_md_texts(ctx)
    if not claude_texts:
        return ()

    return tuple(
        _overlap_result(memory, anchor, path, text)
        for memory in store.memories
        for anchor in extract_anchors(memory.body)
        for path, text in claude_texts.items()
        if anchor in text
    )


def _overlap_result(memory: Memory, anchor: str, path: Path, text: str) -> CheckResult:
    """Info finding that ``anchor`` appears in both the memory body and a CLAUDE.md."""
    mem_idx = memory.body.find(anchor)
    excerpt_memory = memory.body[max(0, mem_idx - 40) : mem_idx + len(anchor) + 40]
    idx = text.find(anchor)
    excerpt_claude = text[max(0, idx - 40) : idx + len(anchor) + 40]
    return CheckResult(
        check_id="contradiction-topic-overlap",
        severity="info",
        target=memory.slug,
        message=f"'{anchor}' is mentioned in both {memory.slug}.md and {path.name} — CLAUDE.md wins in any conflict",
        fixable=False,
        detail=f"memory: ...{excerpt_memory}...\nclaude_md: ...{excerpt_claude}...",
    )
