"""Parse Copilot's ``ccr-overview-v2`` review bodies into structured findings.

Copilot states each finding twice. The inline review thread carries the finding
itself; the summary review body carries the reviewer's own severity, its own
count, and the section (``Open``, ``Previously missed``) that says whether it
has raised the concern before and been ignored.

Two classes of finding live only in that body:

* **Unlinked findings.** ``Previously missed`` entries are written inline with
  no ``#discussion_r`` anchor and no review thread anywhere on the PR, so no
  thread query reaches them.
* **Zero-width-space paths.** GitHub injects U+200B into rendered file paths,
  so a path used verbatim matches no file on disk and the mismatch is invisible
  in a terminal.

The parse is deliberately line-oriented: the ``<details>`` blocks nest, so a
``(?s)<details>.*?</details>`` pattern spans section boundaries and attributes
findings to the wrong section.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from core.github.authors import COPILOT_LOGIN, normalize_login
from core.overview_body import _claimed_count, _section_counts, _verdict, parse_body
from core.overview_findings import Finding, _merge_drifted

OVERVIEW_MARKER = "<!-- ccr-overview-v2 -->"
#: Section holding findings still outstanding in the newest overview.
OPEN_SECTION = "open"


def is_copilot_overview(body: dict[str, Any]) -> bool:
    """True when this review body is an overview *written by Copilot*.

    The author check is not decoration. Review bodies from humans are preserved
    alongside bot ones, and downstream triage trusts this output over a thread's
    own resolution state — so selecting on the HTML marker alone would let
    anyone who pastes that string decide which threads get reopened.
    """
    text = body.get("body") or ""
    if OVERVIEW_MARKER not in text:
        return False
    if body.get("author_kind") != "bot":
        return False
    return normalize_login(body.get("author")) == COPILOT_LOGIN


def _sort_key(body: dict[str, Any]) -> tuple[str, int]:
    """Order oldest-to-newest, breaking timestamp ties on review id."""
    return (body.get("submitted_at") or "", int(body.get("review_id") or 0))


def _open_findings(findings: dict[str, Finding], newest_review_id: Any) -> int:
    """Findings the newest overview listed as still open."""
    return sum(
        1
        for f in findings.values()
        if f.source_review_id == newest_review_id
        and " ".join((f.section or "").lower().split()) == OPEN_SECTION
    )


def _parsed_section_counts(findings: dict[str, Finding], newest_review_id: Any) -> dict[str, int]:
    """How many entries the newest review actually parsed into each section.

    Counts both linked and unlinked findings — a declared ``Previously missed``
    block with no ``#discussion_r`` anchor is exactly the case a headline-only
    check cannot see, since unlinked findings never touch the ``Findings:``
    count in the first place.
    """
    counts: dict[str, int] = {}
    for f in findings.values():
        if f.source_review_id != newest_review_id:
            continue
        key = " ".join((f.section or "").lower().split())
        counts[key] = counts.get(key, 0) + 1
    return counts


def _shortfall(
    claimed: int | None,
    findings: dict[str, Finding],
    newest_review_id: Any,
    declared_sections: dict[str, int],
) -> int:
    """How much the newest overview declared but we did not parse.

    Two independent checks combined:

    1. The headline vs. ``Open``. The ``Findings:`` count matches the ``Open``
       section — on PR #395 ``Findings: 4`` sits beside ``Open (4)`` while
       ``Resolved since last review (2)`` is extra — so counting every parsed
       finding from every section would let resolved entries mask a genuinely
       missing open one.
    2. Every declared section (``Previously missed``, ``Resolved since last
       review``, and ``Open`` too) against how many entries actually parsed into it
       from the newest review. The positive per-section gaps are summed so that
       two sections each missing one entry are counted as two, not one. This is
       the only way to notice a section whose entries are unlinked and therefore
       invisible to the headline count: an explicit ``Findings: None`` can never
       produce a shortfall under check 1 alone, so a ``Previously missed (1)``
       block that fails to parse would report ``status: ok`` with zero evidence
       anything broke.

    The combination rule avoids double-counting ``Open`` entries while still
    capturing every independent non-Open gap:

      open_component = max(open_shortfall, open_section_gap)

    where ``open_section_gap`` is the positive gap for the declared ``Open``
    section (0 when ``Open`` was not declared — e.g. when the Open header itself
    failed to parse, so ``declared_sections`` has no Open entry).

    Every positive gap for a NON-Open declared section is then summed on top.
    Return ``open_component + non_open_sum``.

    Example: headline ``Findings: 1``, Open header absent (not in
    ``declared_sections``), ``Previously missed (1)`` declared but its entry
    fails to parse.  ``open_shortfall = 1``, ``open_section_gap = 0``,
    ``open_component = 1``, ``non_open_sum = 1`` → total 2.

    A section whose declared count matches its parsed count contributes no
    shortfall — a fully-parsed ``Resolved since last review (4)`` is not
    penalised for not being ``Open``.
    """
    parsed = _parsed_section_counts(findings, newest_review_id)
    open_shortfall = (
        0 if claimed is None else max(0, claimed - _open_findings(findings, newest_review_id))
    )

    open_section_gap = 0
    non_open_sum = 0
    for name, declared_count in declared_sections.items():
        key = " ".join(name.lower().split())
        gap = declared_count - parsed.get(key, 0)
        if gap <= 0:
            continue
        if key == OPEN_SECTION:
            open_section_gap = gap
        else:
            non_open_sum += gap

    open_component = max(open_shortfall, open_section_gap)
    return open_component + non_open_sum


def _comment_index(threads: list[dict[str, Any]]) -> dict[str, str]:
    """Map every comment id to its thread, not just each thread's first.

    A ``#discussion_r`` anchor can name a reply inside a thread, so a
    first-comment-only index reports such a citation as unreachable.
    """
    index: dict[str, str] = {}
    for thread in threads:
        thread_id = thread.get("thread_id")
        if not thread_id:
            # A review body or issue comment carries no resolvable thread id;
            # indexing it would map a citation to None and read as a match.
            continue
        for comment in thread.get("comments") or []:
            if comment.get("database_id") is not None:
                index[str(comment["database_id"])] = str(thread_id)
    return index


def _stale_unlinked_by_path(
    findings: dict[str, Finding], newest_review_id: Any
) -> dict[str, list[str]]:
    """Path → sorted list of stale unlinked finding ids that cite it.

    "Stale" means the finding is unlinked and not from the newest review.
    Used by ``_reconcile`` to fill ``prior_same_path`` for current findings.
    """
    by_path: dict[str, list[str]] = {}
    for fid, entry in findings.items():
        if entry.linked or entry.source_review_id == newest_review_id:
            continue
        id_path = entry.id_path
        if id_path:
            by_path.setdefault(id_path, []).append(fid)
    return by_path


def _reconcile(
    findings: dict[str, Finding],
    comment_to_thread: dict[str, str],
    newest_review_id: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]], set[str], list[str]]:
    """Attach thread ids to findings and collect the citations that miss.

    Also computes per-finding ``current`` and ``prior_same_path`` fields and
    returns a sorted ``stale_unlinked`` list of non-current unlinked ids.
    """
    by_path = _stale_unlinked_by_path(findings, newest_review_id)
    out: dict[str, Any] = {}
    cited_not_found: list[dict[str, Any]] = []
    cited_threads: set[str] = set()
    stale_unlinked: list[str] = []

    for fid, entry in findings.items():
        is_current = entry.source_review_id == newest_review_id
        thread_id = comment_to_thread.get(fid) if entry.linked else None
        prior = _prior_same_path(entry, is_current, by_path)
        record = entry.as_dict(current=is_current, prior_same_path=prior)
        record["thread_id"] = thread_id
        record["resolvable"] = bool(thread_id)
        out[fid] = record

        if thread_id:
            cited_threads.add(thread_id)
        elif entry.linked:
            # Unlinked findings have no thread by construction, so only a
            # linked citation that misses means the fetch dropped something.
            cited_not_found.append(
                {"database_id": fid, "title": entry.title, "section": entry.section}
            )

        if not entry.linked and not is_current:
            stale_unlinked.append(fid)

    return out, cited_not_found, cited_threads, sorted(stale_unlinked)


def _prior_same_path(entry: Finding, is_current: bool, by_path: dict[str, list[str]]) -> list[str]:
    """Stale unlinked finding ids on the same path as ``entry``, if current."""
    if not is_current or entry.linked:
        return []
    id_path = entry.id_path
    return by_path.get(id_path, []) if id_path else []


def parse_overview(
    review_bodies: list[dict[str, Any]],
    threads: list[dict[str, Any]] | None = None,
    pr_number: str = "",
    repo_files: Iterable[str] = (),
) -> dict[str, Any]:
    """Parse Copilot overviews and the newest Claude review into one result.

    Copilot overview bodies are reconciled against ``threads``. The newest
    ``@claude review`` comment is folded in as well: its findings join
    ``findings`` under ``claude:`` ids, and ``claude_review`` summarises it.
    ``present`` is about Copilot alone and does NOT gate the ``claude:``
    findings: a consumer branching on it must also read
    ``claude_review.present``. ``repo_files`` lets a bare cited filename
    resolve to its tracked path.
    """
    from core.claude_review import parse_claude_reviews

    result = _parse_copilot(review_bodies, threads, pr_number)
    summary, claude_findings = parse_claude_reviews(threads or [], repo_files)
    result["findings"].update(claude_findings)
    result["claude_review"] = summary
    return result


def _parse_copilot(
    review_bodies: list[dict[str, Any]],
    threads: list[dict[str, Any]] | None,
    pr_number: str,
) -> dict[str, Any]:
    overviews = sorted((b for b in review_bodies if is_copilot_overview(b)), key=_sort_key)

    if not overviews:
        return {
            "pr_number": pr_number,
            "present": False,
            "status": "ok",
            "parse_shortfall": 0,
            "findings": {},
            "previously_missed": [],
            "cited_not_found": [],
            "threads_not_cited": [],
            "stale_unlinked": [],
        }

    findings: dict[str, Finding] = {}
    for body in overviews:
        parse_body(body, findings)
    findings = _merge_drifted(findings)

    newest = overviews[-1]
    newest_review_id = newest.get("review_id")
    claimed = _claimed_count(newest)
    declared_sections = _section_counts(newest)
    shortfall = _shortfall(claimed, findings, newest_review_id, declared_sections)
    comment_to_thread = _comment_index(threads or [])
    out, cited_not_found, cited_threads, stale_unlinked = _reconcile(
        findings, comment_to_thread, newest_review_id
    )

    return {
        "pr_number": pr_number,
        "present": True,
        "status": "partial" if shortfall else "ok",
        "parse_shortfall": shortfall,
        "newest": {
            "review_id": newest_review_id,
            "submitted_at": newest.get("submitted_at"),
            "verdict": _verdict(newest),
            "findings_claimed": claimed,
            "sections": declared_sections,
        },
        "findings": out,
        "previously_missed": sorted(fid for fid, f in findings.items() if f.previously_missed),
        "cited_not_found": cited_not_found,
        # Only real threads can be "uncited": threads.json also carries
        # review-body and issue-comment entries with thread_id null, and
        # sorting those against strings raises TypeError.
        "threads_not_cited": sorted(
            str(t["thread_id"])
            for t in (threads or [])
            if t.get("thread_id") and t["thread_id"] not in cited_threads
        ),
        # Sorted ids of unlinked findings that are NOT from the newest review.
        # These were raised in an earlier run and the newest overview no
        # longer lists them — either fixed, or re-raised under a new title.
        "stale_unlinked": stale_unlinked,
    }
