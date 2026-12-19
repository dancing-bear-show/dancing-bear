"""Line-oriented parser for one overview review body."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from core.overview_findings import Finding, _norm_title, _record
from core.overview_paths import classify_repo_path, strip_zwsp

#: Old format: ``<Name> (N)`` — group(1)=name, group(2)=count.
_SECTION = re.compile(r"<summary><strong>(.*?)\s*\((\d+)\)</strong></summary>")
#: New format: ``<N> <name>`` — group(1)=count, group(2)=name.
_SECTION_NEW = re.compile(r"<summary><strong>(\d+)\s+(.+?)</strong></summary>")
#: Marker for any ``<strong>`` section header; used to detect count-less ones
#: such as ``What changed in this PR`` that must end the current findings scope.
_SECTION_HEADER = re.compile(r"<summary><strong>")
#: Greedy title so a `]` inside it — `list[str]`, `foo[bar]` — does not end
#: the capture early. Accepts both bare ``#discussion_r<id>`` anchors and full
#: GitHub URLs ``https://...#discussion_r<id>``; ``[^)]*`` backtracks to the
#: ``#`` prefix when the URL is long.
_LINK = re.compile(r"\[(.+)\]\([^)]*#discussion_r(\d+)\)")
#: ``**No open issues**`` headline — an explicit zero in the new body format.
_NO_OPEN_ISSUES = re.compile(r"\*\*No open issues\*\*", re.IGNORECASE)
_SEVERITY = re.compile(r'alt="([^"]*?)\s*severity"', re.IGNORECASE)
_SUMMARY_TITLE = re.compile(r"</picture>\s*(.+?)\s*</summary>")
_PATH_LINE = re.compile(r"^`([^`]+):(\d+)`$")
_CLAIMED_LINE = re.compile(r"\*\*Findings:\*\*(.*)")
_CLAIMED_COUNT = re.compile(r"(\d+)\s*<picture")
#: `### 🟡 Changes recommended` — the emoji is optional and is stripped.
_VERDICT = re.compile(r"^###\s*(.+?)\s*$", re.MULTILINE)


#: Maps lowercase-collapsed raw section names to their canonical display form.
#: Covers both old-format (e.g. ``"Open"``) and new-format (e.g. ``"open issues"``)
#: headers so both produce identical ``section`` and ``sections`` values.
_SECTION_NAME_CANON: dict[str, str] = {
    "open": "Open",
    "open issue": "Open",
    "open issues": "Open",
    "resolved since last review": "Resolved since last review",
    "previously missed": "Previously missed",
}


def _canon_section(name: str) -> str:
    """Canonical display name for a section, normalising old and new formats.

    Old-format ``Open (N)`` yields name ``"Open"``; new-format ``N open issues``
    yields name ``"open issues"``.  Both collapse to ``"Open"`` after
    normalisation, keeping downstream comparisons against ``OPEN_SECTION``
    consistent.  Unknown names pass through verbatim so future sections survive.
    """
    key = " ".join(name.lower().split())
    return _SECTION_NAME_CANON.get(key, name)


@dataclass
class _Pending:
    """An unlinked finding being accumulated across the lines of its block."""

    section: str
    title: str | None
    severity: str | None
    path: str | None = None
    line: int | None = None
    path_rejected: str | None = None
    path_rejected_reason: str | None = None
    # The normalised form of a PROTECTED path: never exposed as `path` (so it
    # can't be dispatched) but still used for the id, keeping it stable.
    id_path: str | None = None
    lines: list[str] = field(default_factory=list)

    def absorb(self, raw: str) -> None:
        """Take a path line if we still need one, otherwise body text."""
        match = _PATH_LINE.match(strip_zwsp(raw).strip())
        if match and self.line is None:
            normalised, reason = classify_repo_path(match.group(1))
            if reason is None:
                self.path = normalised
            else:
                self.path_rejected = strip_zwsp(match.group(1)).strip()
                self.path_rejected_reason = reason
                self.id_path = normalised
            self.line = int(match.group(2))
        elif raw.strip():
            self.lines.append(strip_zwsp(raw))

    @property
    def finding_id(self) -> str:
        located = self.path or self.id_path
        if located:
            return f"unlinked:{located}:{self.line}"
        seed = f"{self.title or ''}\0{self.path_rejected or ''}"
        digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]  # nosec B324 - key derivation, not security
        return f"unlinked:{digest}"

    @property
    def body(self) -> str:
        return "\n".join(x for x in self.lines if x.strip())


def _starts_unlinked(raw: str) -> bool:
    """A nested summary carrying a severity badge but no anchor."""
    return "<summary>" in raw and "severity" in raw and "#discussion_r" not in raw


def _open_pending(raw: str, section: str) -> _Pending:
    title = _SUMMARY_TITLE.search(raw)
    severity = _SEVERITY.search(raw)
    return _Pending(
        section=section,
        title=strip_zwsp(title.group(1)) if title else None,
        severity=severity.group(1) if severity else None,
    )


def _match_section_header(raw: str) -> tuple[str | None, bool]:
    """Return ``(canonical_name, is_header)`` for a possible section-header line.

    ``(name, True)``  — a counted header; ``name`` is the canonical section name.
    ``(None, True)``  — a count-less header (e.g. ``What changed in this PR``);
                        the caller should end the current findings scope.
    ``(None, False)`` — not a section header.
    """
    m = _SECTION.search(raw)
    if m:
        return _canon_section(m.group(1)), True
    m = _SECTION_NEW.search(raw)
    if m:
        return _canon_section(m.group(2)), True
    if _SECTION_HEADER.search(raw):
        return None, True
    return None, False


def _record_linked(
    findings: dict[str, Finding],
    link: re.Match[str],
    raw: str,
    section: str,
    review: dict[str, Any],
) -> None:
    severity = _SEVERITY.search(raw)
    _record(
        findings,
        link.group(2),
        section,
        review,
        title=link.group(1),
        linked=True,
        severity=severity.group(1) if severity else None,
    )


def _unlinked_slot(
    findings: dict[str, Finding], base: str, title: str | None, taken: set[str]
) -> str:
    """Pick the id an unlinked finding records under.

    ``path:line`` alone is not an identity. Two different findings can cite
    one line in the same review, and across reviews a NEW finding can land on
    the line an old one cited (a fix frees it, the next finding takes it). A
    bare path:line key made the newcomer overwrite the old entry and inherit
    its section history — losing the old finding and falsely marking the new
    one "previously missed". So walk ``base``, ``base#2``, ``base#3`` … and
    take the first slot not already used by this review whose existing
    occupant, if any, has the same title. Matching on title rather than on
    position also keeps ids stable when a later review lists the same
    findings in a different order.
    """
    wanted = _norm_title(title)
    n = 1
    while True:
        fid = base if n == 1 else f"{base}#{n}"
        if fid not in taken:
            occupant = findings.get(fid)
            if occupant is None or _norm_title(occupant.title) == wanted:
                return fid
        n += 1


def _record_unlinked(
    findings: dict[str, Finding], pending: _Pending, review: dict[str, Any], taken: set[str]
) -> None:
    """Record a finished unlinked block under its identity slot."""
    fid = _unlinked_slot(findings, pending.finding_id, pending.title, taken)
    taken.add(fid)
    _record(
        findings,
        fid,
        pending.section,
        review,
        title=pending.title,
        severity=pending.severity,
        linked=False,
        path=pending.path,
        line=pending.line,
        body=pending.body,
        path_rejected=pending.path_rejected,
        path_rejected_reason=pending.path_rejected_reason,
        id_path=pending.path or pending.id_path,
    )


def parse_body(review: dict[str, Any], findings: dict[str, Finding]) -> None:
    """Fold one overview review body into ``findings``, newest call winning."""
    section: str | None = None
    pending: _Pending | None = None
    taken: set[str] = set()  # unlinked ids already recorded by this review

    for raw in (review.get("body") or "").splitlines():
        section_name, is_header = _match_section_header(raw)
        if is_header:
            # A counted header starts a new findings section; a count-less one
            # (e.g. ``What changed in this PR``) ends the scope without
            # starting a new one, so its content is never attributed to a
            # findings section.
            section = section_name  # None for count-less, name for counted
            pending = None
            continue

        link = _LINK.search(raw)
        if link and section:
            _record_linked(findings, link, raw, section, review)
            pending = None
        elif section and _starts_unlinked(raw):
            pending = _open_pending(raw, section)
        elif pending is None:
            continue
        elif raw.strip() == "</details>":
            _record_unlinked(findings, pending, review, taken)
            pending = None
        else:
            pending.absorb(raw)


def _claimed_count(review: dict[str, Any]) -> int | None:
    """The reviewer's own headline count, or None when absent.

    Three sources are tried in order:

    1. **Old format** — ``**Findings:**`` line with per-severity badges:
       ``**Findings:** 7 <High picture> · 8 <Medium picture>`` means fifteen.
       Reading only the first number understates it, which hides a shortfall
       the count exists to expose.  Sum every count on the line.
       A content of ``"None"`` (case-insensitive) returns 0 rather than None:
       it is an explicit zero that enables the ``parse_shortfall`` tripwire,
       while Python ``None`` means the line was absent and the tripwire is off.
       A line with no parseable number and not ``"None"`` returns None.

    2. **New format explicit zero** — ``**No open issues**`` headline returns 0.
       This is the new-format equivalent of ``**Findings:** None``.

    3. **New format fallback** — when neither headline is present, the declared
       count of the ``Open`` section (if any) is used as the claim.  This is
       the only source of a headline count in the new body format when there
       are open issues.

    Returning ``None`` means the count is unknown and the tripwire is disabled.
    """
    body = review.get("body") or ""
    # 1. Old format: **Findings:** line with per-severity badges.
    line = _CLAIMED_LINE.search(body)
    if line:
        content = line.group(1)
        # Strip HTML tags to get the visible text, then check for the word "None".
        visible = re.sub(r"<[^>]+>", "", content).strip()
        if visible.lower() == "none":
            return 0
        counts = [int(n) for n in _CLAIMED_COUNT.findall(content)]
        return sum(counts) if counts else None
    # 2. New format: **No open issues** means an explicit zero.
    if _NO_OPEN_ISSUES.search(body):
        return 0
    # 3. New format fallback: derive from the declared Open section count.
    return _section_counts(review).get(_canon_section("open"))


def _verdict(review: dict[str, Any]) -> str | None:
    """The overview's headline verdict, e.g. "Changes recommended".

    Taken from the first `### ` heading, with any leading status emoji
    stripped so the value is comparable across the 🟡/🔴/🟢 variants.
    """
    match = _VERDICT.search(review.get("body") or "")
    if not match:
        return None
    text = match.group(1)
    # Drop a leading non-alphanumeric run (the status emoji and its space).
    return re.sub(r"^[^\w]+", "", text).strip() or None


def _section_counts(review: dict[str, Any]) -> dict[str, int]:
    """Each section's own declared count, e.g. {"Open": 9}.

    This is what the overview SAYS each section holds, which is not
    necessarily what parsed out of it — the difference is the signal.
    Handles both old-format ``<Name> (N)`` and new-format ``<N> <name>`` headers;
    section names are normalised to their canonical form via ``_canon_section``.
    """
    result: dict[str, int] = {}
    for raw in (review.get("body") or "").splitlines():
        m = _SECTION.search(raw)
        if m:
            result[_canon_section(m.group(1))] = int(m.group(2))
            continue
        m = _SECTION_NEW.search(raw)
        if m:
            result[_canon_section(m.group(2))] = int(m.group(1))
    return result
