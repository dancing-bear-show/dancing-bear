"""The thread-id coherence gate: triage ids and discriminators against the fetch.

``check_thread_ids`` and ``apply_relabels`` back the ``check-thread-ids``
subcommand; the shared readers and fingerprints are in :mod:`review_ids`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.fileutil import atomic_write_json
from workflow.param_guard import load_params
from workflow.review_ids import _db_id, _first_comment, _list_at, body_fingerprint

DISCRIMINATOR_DATABASE_ID = "database_id"
DISCRIMINATOR_FINGERPRINT = "fingerprint"

#: Coherence issue kinds. Every one of them halts the gate.
ISSUE_ABSENT = "thread_id is not in threads.json"
ISSUE_BAD_DISCRIMINATOR = "discriminator is missing or not database_id|fingerprint"
ISSUE_NO_RECORDED_VALUE = "the named discriminator has no recorded value"
ISSUE_FETCH_HAS_NO_VALUE = "threads.json has no value for the named discriminator"
ISSUE_MISMATCH = "discriminator differs from threads.json (swapped or wrong id)"
ISSUE_RELABEL = "coordinates differ from threads.json (repairable with --repair)"


@dataclass(frozen=True)
class Relabel:
    """A triage entry whose id and discriminator check out but whose
    coordinates do not. The id is the identity; the fetch's coordinates win."""

    index: int
    thread_id: str
    old_path: object
    old_line: object
    path: object
    line: object


@dataclass(frozen=True)
class CoherenceResult:
    """Outcome of the id-coherence gate."""

    checked: int
    skipped_null: int
    relabels: tuple[Relabel, ...] = ()
    issues: tuple[str, ...] = ()

    def halts(self, *, repair: bool) -> tuple[str, ...]:
        """Everything that stops the gate. Empty means pass.

        A relabel halts too unless the caller is going to repair it: the
        resolve-threads gate runs after repair and must see matching
        coordinates, while fix-dispatch is where repair belongs.
        """
        if repair:
            return self.issues
        return self.issues + tuple(
            f"triage threads[{r.index}]: {ISSUE_RELABEL}" for r in self.relabels
        )


def _fetch_map(threads_path: str | Path) -> dict[str, dict[str, Any]]:
    """Key threads.json by thread_id. A repeated id makes the fetch ambiguous."""
    threads = _list_at(load_params(threads_path, key=None), "threads", threads_path)
    by_id: dict[str, dict[str, Any]] = {}
    for index, thread in enumerate(threads):
        if not isinstance(thread, dict):
            raise ValueError(f"{threads_path}: threads[{index}] is not a JSON object")
        thread_id = thread.get("thread_id")
        if thread_id is None:
            continue
        if not isinstance(thread_id, str) or thread_id in by_id:
            raise ValueError(
                f"{threads_path}: threads[{index}] has a non-string or repeated thread_id"
            )
        by_id[thread_id] = thread
    return by_id


def _recorded_and_fetched(
    kind: object, entry: dict[str, Any], fetched: dict[str, Any]
) -> tuple[str | None, str | None]:
    """Return (value triage recorded, value the fetch holds) for ``kind``, as text."""
    first = _first_comment(fetched)
    if kind == DISCRIMINATOR_DATABASE_ID:
        held_id = _db_id(entry.get("comment_database_id"))
        truth_id = _db_id(first.get("database_id"))
        return (
            None if held_id is None else str(held_id),
            None if truth_id is None else str(truth_id),
        )
    held = entry.get("body_fingerprint")
    body = first.get("body")
    return (
        held if isinstance(held, str) and held else None,
        body_fingerprint(body) if isinstance(body, str) else None,
    )


def _discriminator_issue(entry: dict[str, Any], fetched: dict[str, Any]) -> str | None:
    """Compare the discriminator triage NAMED against the fetch's."""
    kind = entry.get("discriminator")
    if kind not in (DISCRIMINATOR_DATABASE_ID, DISCRIMINATOR_FINGERPRINT):
        return ISSUE_BAD_DISCRIMINATOR
    held, truth = _recorded_and_fetched(kind, entry, fetched)
    if held is None:
        return ISSUE_NO_RECORDED_VALUE
    if truth is None:
        return ISSUE_FETCH_HAS_NO_VALUE
    return None if held == truth else ISSUE_MISMATCH


def _relabel(
    index: int, thread_id: str, entry: dict[str, Any], fetched: dict[str, Any]
) -> Relabel | None:
    if (entry.get("path"), entry.get("line")) == (fetched.get("path"), fetched.get("line")):
        return None
    return Relabel(
        index=index,
        thread_id=thread_id,
        old_path=entry.get("path"),
        old_line=entry.get("line"),
        path=fetched.get("path"),
        line=fetched.get("line"),
    )


def check_thread_ids(threads_path: str | Path, triage_path: str | Path) -> CoherenceResult:
    """Check every non-null thread_id in triage.json against threads.json.

    Per entry, in order: a null thread_id is skipped (review-body and
    issue-comment findings legitimately have none); the id must exist in the
    fetch; the discriminator triage NAMED (``database_id`` preferred,
    ``fingerprint`` as fallback) must match the fetch's. A discriminator
    mismatch halts even when coordinates match -- that is the swap case, and
    coordinates are exactly what cannot tell a swapped pair apart. Only once
    the id and discriminator agree is a coordinate difference treated as a
    relabel, which is repairable.

    Raises:
        ValueError: if either file is unreadable or not the expected shape.
    """
    by_id = _fetch_map(threads_path)
    entries = _list_at(load_params(triage_path, key=None), "threads", triage_path)
    checked = skipped = 0
    relabels: list[Relabel] = []
    issues: list[str] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"{triage_path}: threads[{index}] is not a JSON object")
        thread_id = entry.get("thread_id")
        if thread_id is None:
            skipped += 1
            continue
        checked += 1
        fetched = by_id.get(thread_id) if isinstance(thread_id, str) else None
        issue = ISSUE_ABSENT if fetched is None else _discriminator_issue(entry, fetched)
        if issue or fetched is None:
            issues.append(f"triage threads[{index}]: {issue}")
            continue
        relabel = _relabel(index, thread_id, entry, fetched)
        if relabel:
            relabels.append(relabel)
    return CoherenceResult(checked, skipped, tuple(relabels), tuple(issues))


def apply_relabels(triage_path: str | Path, relabels: tuple[Relabel, ...]) -> None:
    """Rewrite triage.json with the fetch's coordinates, recording each change.

    Appends to ``_id_repairs`` so the run stays auditable. Written atomically.
    """
    doc = load_params(triage_path, key=None)
    entries = _list_at(doc, "threads", triage_path)
    log = doc.get("_id_repairs")
    repairs: list[Any] = log if isinstance(log, list) else []
    for r in relabels:
        entries[r.index]["path"] = r.path
        entries[r.index]["line"] = r.line
        repairs.append(
            {
                "thread_id": r.thread_id,
                "from": {"path": r.old_path, "line": r.old_line},
                "to": {"path": r.path, "line": r.line},
            }
        )
    doc["_id_repairs"] = repairs
    atomic_write_json(triage_path, doc)
