"""Finding model and merge/dedupe helpers for overview findings."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from core.overview_paths import file_id, strip_zwsp

#: Section naming findings the reviewer already raised and saw go unaddressed.
PREVIOUSLY_MISSED = "previously missed"


@dataclass
class Finding:
    """One finding from an overview body, linked to a thread or not."""

    id: str
    title: str | None = None
    severity: str | None = None
    section: str | None = None
    sections: list[str] = field(default_factory=list)
    linked: bool = True
    path: str | None = None
    line: int | None = None
    body: str | None = None
    path_rejected: str | None = None
    path_rejected_reason: str | None = None
    # The normalised path this finding's id was built from — `path` for a safe
    # one, the withheld path for a protected one. Never dispatched; only used
    # to match same-file findings for prior_same_path.
    id_path: str | None = None
    source_review_id: int | None = None
    source_submitted_at: str | None = None

    @property
    def previously_missed(self) -> bool:
        """True when this finding has ever sat under "Previously missed".

        Matched on the whole normalised section name, not a substring: a
        section such as "Dismissed" contains "missed" and would otherwise be
        read as the reviewer having raised the finding before — inverting the
        signal, since a dismissed finding is the opposite of a repeat offender.
        """
        return any(" ".join(s.lower().split()) == PREVIOUSLY_MISSED for s in self.sections)

    def as_dict(
        self, *, current: bool = False, prior_same_path: list[str] | None = None
    ) -> dict[str, Any]:
        return {
            "title": self.title,
            "severity": self.severity,
            "section": self.section,
            "sections": list(self.sections),
            "previously_missed": self.previously_missed,
            "linked": self.linked,
            "resolvable": self.linked,
            "path": self.path,
            "line": self.line,
            "body": self.body,
            # The path the reviewer text cited when classify_repo_path()
            # refused it (zero-width spaces stripped). Set means "report,
            # never dispatch". The reason says why: ESCAPES_REPO or
            # PROTECTED_PATH.
            "path_rejected": self.path_rejected,
            "path_rejected_reason": self.path_rejected_reason,
            "file_id": file_id(self.id),
            "source_review_id": self.source_review_id,
            "source_submitted_at": self.source_submitted_at,
            # True iff this finding's source_review_id equals the newest
            # overview's review_id. Stale findings came from an earlier run
            # and are no longer listed by Copilot.
            "current": current,
            # For a CURRENT unlinked finding: sorted ids of non-current
            # unlinked findings that cite the same path (a re-raise with a
            # reworded title). Empty for linked findings and for non-current
            # ones.
            "prior_same_path": sorted(prior_same_path) if prior_same_path else [],
        }


def _record(
    findings: dict[str, Finding], fid: str, section: str, review: dict[str, Any], **attrs: Any
) -> Finding:
    """Upsert a finding, unioning its section history.

    ``review`` is the review body being folded, not the finding's own text —
    a finding's ``body`` arrives through ``attrs``.
    """
    entry = findings.setdefault(fid, Finding(id=fid))
    for key, value in attrs.items():
        setattr(entry, key, value)
    entry.section = section
    if section not in entry.sections:
        entry.sections.append(section)
    entry.source_review_id = review.get("review_id")
    entry.source_submitted_at = review.get("submitted_at")
    return entry


def _norm_title(title: str | None) -> str:
    """A title compared for identity: zero-width spaces gone, spaces collapsed."""
    return re.sub(r"\s+", " ", strip_zwsp(title or "")).strip()


def _dedupe_key(entry: Finding) -> tuple[str, str] | None:
    """Unlinked findings keyed on path+title, since line numbers drift.

    A fix round moves the line an unlinked finding cites, so the same finding
    arrives under two keys across two reviews and splits its own
    repeat-offender history.
    """
    if entry.linked or not entry.path:
        return None
    title = _norm_title(entry.title)
    if not title:
        # No title means no identity beyond the path, and two unrelated
        # findings in one file would merge on (path, ""). Never merge those.
        return None
    return (entry.path, title)


def _merge_drifted(findings: dict[str, Finding]) -> dict[str, Finding]:
    """Collapse unlinked findings that differ only by a drifted line number."""
    by_key: dict[tuple[str, str], str] = {}
    merged: dict[str, Finding] = {}

    for fid, entry in findings.items():
        key = _dedupe_key(entry)
        if key is None:
            merged[fid] = entry
            continue
        previous = by_key.get(key)
        if previous is None or merged[previous].source_review_id == entry.source_review_id:
            # Line drift is a cross-review phenomenon. Two entries last seen in
            # the SAME review were listed side by side, so they are distinct
            # findings that happen to share a path and title — never merge.
            by_key.setdefault(key, fid)
            merged[fid] = entry
            continue
        kept = merged[previous]
        for section in entry.sections:
            if section not in kept.sections:
                kept.sections.append(section)
        # The later-folded entry is the newer one, so every field describing
        # the finding's CURRENT state comes from it — the body included. It is
        # the text triage and the fixer act on, and keeping the older copy
        # feeds them review prose that the newer occurrence already replaced.
        kept.line, kept.path = entry.line, entry.path
        kept.section, kept.severity = entry.section, entry.severity
        kept.title = entry.title or kept.title
        kept.body = entry.body or kept.body
        kept.source_review_id = entry.source_review_id
        kept.source_submitted_at = entry.source_submitted_at

    return merged
