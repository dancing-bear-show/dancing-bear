"""Parse the ``@claude review`` comment into per-finding entries.

The Claude GitHub app answers ``@claude review`` with a single PR-level issue
comment, not a review: no threads, no ``#discussion_r`` anchors, nothing a
thread query returns. Each finding is a ``### 🟡 Title`` heading, or a numbered
item under a ``### 🟢 Minor`` heading, and cites its location in backticks as
``path:line``.

Treated as one opaque comment, that is one "context" item and every finding in
it is dropped. This module splits it, so each finding can be triaged and fixed
on its own, the same way an unlinked Copilot overview finding is.

Paths come from bot-written Markdown and are handed to a fixer that edits and
pushes, so they go through the same ``classify_repo_path`` gate as Copilot's.
A bare filename (``cmd_merge.py:261``) is resolved only when exactly one
tracked file has that name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from core.github.authors import normalize_login
from core.github.mutations import reply_to_marker
from core.overview_paths import classify_repo_path, file_id, strip_zwsp

#: Login of the Claude GitHub app, ``[bot]`` suffix stripped.
CLAUDE_LOGIN = "claude"

#: Prefix of every finding id this module emits.
ID_PREFIX = "claude:"

#: The app rewrites one comment in place while it works; only the final
#: version opens with this.
_FINISHED = re.compile(r"Claude finished\b")

_SEVERITY = {"🔴": "High", "🟠": "High", "🟡": "Medium", "🟢": "Low"}
_HEADING = re.compile(r"^(#{2,6})\s+(.*?)\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_NUMBERED = re.compile(r"^\d+[.)]\s+(.*)$")
_BULLET = re.compile(r"^[-*]\s+(.*)$")
#: ``**1. Title.** rest``: group 1 is the text after the number, with the
#: bold markers still open, so ``_item_title`` sees ``**Title.** rest``.
_BOLD_NUMBERED = re.compile(r"^\*\*\d+[.)]\s+(.*)$")
_BOLD_TITLE = re.compile(r"^\*\*(.+?)\*\*\s*(.*)$")
#: A heading that names a group of findings rather than one finding. Anchored
#: to the WHOLE title: "Blocking: race in X" and "Other callers of foo" are
#: single findings, and a first-word match swallowed them.
_GROUP_TITLE = re.compile(
    r"^(minor|nits?|nice[- ]to[- ]haves?|suggestions?|blocking|issues|other)"
    r"(\s+(issues|findings|notes|nits))?\s*(\(\d+\))?\s*:?\s*$",
    re.IGNORECASE,
)
#: `path:line` or `path:line-line` inside backticks; the path's last segment
#: must have an extension, which keeps `a:b` code spans out.
_CITATION = re.compile(r"`([^`\s:]+\.[A-Za-z0-9]+):(\d+)(?:-\d+)?`")
#: The app's "Fix this →" deep link carries a ready-made prompt; it is
#: instructions aimed at an agent, not part of the finding. Matched on the
#: line's start only: the URL's query holds literal parentheses, so a
#: ``\([^)]*\)`` pattern stops inside it and the line survives.
_FIX_LINK = re.compile(r"^\s*\[Fix this[^\]]*\]\(https://claude\.ai/")
#: A comment that only summons the app is not an answer to its review.
_TRIGGER = re.compile(r"^\s*@claude\b", re.IGNORECASE)


@dataclass
class ClaudeFinding:
    """One finding split out of a Claude review comment."""

    title: str
    severity: str
    section: str
    body_lines: list[str]

    @property
    def body(self) -> str:
        lines = [ln for ln in self.body_lines if not _FIX_LINK.match(ln)]
        return "\n".join(lines).strip()


def _first_comment(entry: dict[str, Any]) -> dict[str, Any]:
    comments = entry.get("comments") or [{}]
    return comments[0] or {}


def _order(entry: dict[str, Any]) -> tuple[str, int]:
    comment = _first_comment(entry)
    return (comment.get("created_at") or "", int(comment.get("database_id") or 0))


def is_claude_review(entry: dict[str, Any]) -> bool:
    """True for a finished review comment authored by the Claude app.

    The author check matters for the same reason as Copilot's: anyone can
    paste "Claude finished" into a comment, and these findings get fixed and
    pushed unattended.
    """
    if entry.get("source") != "issue-comment" or entry.get("author_kind") != "bot":
        return False
    if normalize_login(entry.get("author")) != CLAUDE_LOGIN:
        return False
    head = (_first_comment(entry).get("body") or "").lstrip().splitlines()[:1]
    return bool(head and _FINISHED.search(head[0]))


def _severity_of(text: str) -> tuple[str | None, str]:
    """Split a leading severity emoji off ``text``."""
    stripped = text.lstrip()
    for emoji, severity in _SEVERITY.items():
        if stripped.startswith(emoji):
            return severity, stripped[len(emoji) :].lstrip("️ ").strip()
    return None, stripped


def _item_title(text: str) -> tuple[str, str]:
    """``**Title.** rest`` → (``Title``, ``rest``); else the first sentence."""
    match = _BOLD_TITLE.match(text)
    if match:
        return match.group(1).strip().rstrip("."), match.group(2)
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return first.strip().rstrip("."), text


@dataclass
class _Group:
    """A ``### 🟢 Minor`` heading: its items are findings, not its prose."""

    severity: str
    section: str
    level: int
    marker: re.Pattern[str] | None = None  # numbered or bullet, set by the first item
    items: int = 0
    prose: list[str] = field(default_factory=list)


class _Scan:
    """Line-oriented walk; fenced code is carried as body, never parsed."""

    def __init__(self) -> None:
        self.findings: list[ClaudeFinding] = []
        self.current: ClaudeFinding | None = None
        self.level = 0  # heading level the current finding (or its group) opened at
        self.group: _Group | None = None
        self.in_fence = False

    def _close(self) -> None:
        if self.current is not None:
            self.findings.append(self.current)
        self.current = None

    def _close_all(self) -> None:
        self._close()
        group, self.group = self.group, None
        if group is not None and group.items == 0:
            # A group heading over prose, not a list, is one finding. Dropping
            # it would lose the finding with no signal at all.
            self.findings.append(
                ClaudeFinding(group.section, group.severity, group.section, group.prose)
            )

    def _heading(self, level: int, text: str) -> bool:
        severity, title = _severity_of(text)
        open_level = self.group.level if self.group is not None else self.level
        if severity is None and (self.current or self.group) and level > open_level:
            return False  # "#### Suggested fix" inside a finding is its body
        self._close_all()
        if severity is None:
            return True  # "✅ Looks good", "Review of PR #N": not findings
        self.level = level
        if _GROUP_TITLE.match(title):
            self.group = _Group(severity, title, level)
        else:
            self.current = ClaudeFinding(title, severity, title, [])
        return True

    def _item(self, raw: str) -> bool:
        group = self.group
        if group is None:
            return False
        for pattern in (_NUMBERED, _BOLD_NUMBERED, _BULLET):
            match = pattern.match(raw)
            if match and group.marker in (None, pattern):
                # Once a group's first item is numbered, an unindented "- "
                # line is detail under that item, not a finding of its own.
                group.marker = pattern
                group.items += 1
                self._close()
                text = match.group(1)
                if pattern is _BOLD_NUMBERED:
                    text = f"**{text}"
                title, rest = _item_title(text)
                self.current = ClaudeFinding(title, group.severity, group.section, [rest])
                return True
        return False

    def _structural(self, raw: str) -> bool:
        """Handle a line that opens or closes a finding; False if it is body."""
        if raw.strip() == "---":
            self._close_all()
            return True
        heading = _HEADING.match(raw)
        if heading:
            return self._heading(len(heading.group(1)), heading.group(2))
        return self._item(raw)

    def line(self, raw: str) -> None:
        if _FENCE.match(raw):
            self.in_fence = not self.in_fence
        elif not self.in_fence and self._structural(raw):
            return
        if self.current is not None:
            self.current.body_lines.append(raw)
        elif self.group is not None:
            self.group.prose.append(raw)

    def done(self) -> list[ClaudeFinding]:
        self._close_all()
        return self.findings


def split_findings(body: str) -> list[ClaudeFinding]:
    """Every finding in a Claude review body, in the order written."""
    scan = _Scan()
    for raw in strip_zwsp(body).splitlines():
        scan.line(raw)
    return scan.done()


def _basename_index(repo_files: Iterable[str]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for path in repo_files:
        index.setdefault(path.rsplit("/", 1)[-1], []).append(path)
    return index


def _locate(
    finding: ClaudeFinding, by_name: dict[str, list[str]]
) -> tuple[str | None, int | None, str | None, str | None]:
    """First citation → (path, line, path_rejected, path_rejected_reason).

    A bare filename resolves only to a unique tracked file; an ambiguous or
    unknown one leaves the path null rather than guessing.
    """
    match = _CITATION.search(f"{finding.title}\n{finding.body}")
    if not match:
        return None, None, None, None
    cited, line = match.group(1), int(match.group(2))
    if "/" not in cited:
        candidates = by_name.get(cited, [])
        if len(candidates) != 1:
            return None, line, None, None
        cited = candidates[0]
    normalised, reason = classify_repo_path(cited)
    if reason is not None:
        return None, line, normalised or cited, reason
    return normalised, line, None, None


#: Strong answers: the review is done, so its findings are reported, not
#: re-dispatched. A heuristic answer is only a hint for triage.
STRONG_ANSWERS = frozenset({"marker", "reference"})


def _finished_at(comment: dict[str, Any]) -> str:
    """When the review was finished: the app edits one comment in place, so
    ``created_at`` is when the spinner appeared, not when findings landed."""
    return comment.get("updated_at") or comment.get("created_at") or ""


def _answer_reason(review: dict[str, Any], other: dict[str, Any]) -> str | None:
    """Why ``other`` answers ``review``, strongest first, or None.

    - ``marker``: it carries this workflow's reply-to marker for the review,
      whoever posted it (a bot token posts as a bot). Forging one only stops
      a fix from being dispatched; it never edits anything.
    - ``reference``: a human links the review comment itself.
    - ``heuristic``: any later human comment that is not a re-trigger. Too
      weak to act on alone ("LGTM", "rebased"), so it never hides findings.
    """
    comment = _first_comment(other)
    body = comment.get("body") or ""
    review_comment = _first_comment(review)
    if normalize_login(other.get("author")) == CLAUDE_LOGIN:
        return None
    if reply_to_marker(review_comment.get("database_id") or 0) in body:
        return "marker"
    if other.get("author_kind") != "human":
        return None
    if (comment.get("created_at") or "") <= _finished_at(review_comment):
        return None
    if f"issuecomment-{review_comment.get('database_id')}" in body:
        return "reference"
    return None if _TRIGGER.match(body) else "heuristic"


def _answered_by(
    review: dict[str, Any], others: list[dict[str, Any]]
) -> tuple[str | None, dict[str, Any] | None]:
    """The strongest answer to ``review`` among ``others``: (reason, comment).

    That is the termination rule. This workflow's own reply carries the
    reply-to marker, so the next run sees a strong answer and reports the
    findings instead of fixing and replying to them again.
    """
    best: tuple[str | None, dict[str, Any] | None] = (None, None)
    rank = {"marker": 0, "reference": 1, "heuristic": 2}
    for other in others:
        reason = _answer_reason(review, other)
        if reason and (best[0] is None or rank[reason] < rank[best[0]]):
            best = (reason, _first_comment(other))
    return best


def empty_summary() -> dict[str, Any]:
    """The ``claude_review`` block for a PR the Claude app never reviewed."""
    return {
        "present": False,
        "comment_id": None,
        "created_at": None,
        "url": None,
        "answered": False,
        "answered_reason": None,
        "answered_by": None,
        "findings": [],
        "superseded": [],
    }


def _record(
    fid: str,
    finding: ClaudeFinding,
    comment: dict[str, Any],
    *,
    current: bool,
    by_name: dict[str, list[str]],
) -> dict[str, Any]:
    path, line, rejected, reason = _locate(finding, by_name)
    return {
        "source": "claude-review",
        "title": finding.title,
        "severity": finding.severity,
        "section": finding.section,
        "sections": [finding.section],
        "previously_missed": False,
        "linked": False,
        "resolvable": False,
        "path": path,
        "line": line,
        "body": finding.body,
        "path_rejected": rejected,
        "path_rejected_reason": reason,
        "file_id": file_id(fid),
        "source_comment_id": comment.get("database_id"),
        "source_submitted_at": comment.get("created_at"),
        "source_review_id": None,
        "thread_id": None,
        "current": current,
        "prior_same_path": [],
    }


def parse_claude_reviews(
    threads: list[dict[str, Any]], repo_files: Iterable[str] = ()
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Return ``(summary, findings)`` for the newest Claude review on the PR.

    Only the newest finished review is split. An older one reviewed older code
    and is listed under ``superseded`` by comment id. A strongly answered
    review's findings carry ``current: false``: reported, never re-dispatched.
    A heuristic answer leaves them current and names the comment, for triage
    to read.
    """
    reviews = sorted((t for t in threads if is_claude_review(t)), key=_order)
    if not reviews:
        return empty_summary(), {}

    newest = reviews[-1]
    comment = _first_comment(newest)
    issue_comments = sorted((t for t in threads if t.get("source") == "issue-comment"), key=_order)
    reason, answer = _answered_by(newest, issue_comments)
    current = reason not in STRONG_ANSWERS
    by_name = _basename_index(repo_files)

    findings = {
        f"{ID_PREFIX}{comment.get('database_id')}:{n}": finding
        for n, finding in enumerate(split_findings(comment.get("body") or ""), start=1)
    }
    records = {
        fid: _record(fid, finding, comment, current=current, by_name=by_name)
        for fid, finding in findings.items()
    }
    summary = {
        "present": True,
        "comment_id": comment.get("database_id"),
        "created_at": comment.get("created_at"),
        "url": comment.get("url"),
        "answered": reason is not None,
        "answered_reason": reason,
        "answered_by": (answer or {}).get("url"),
        "findings": list(records),
        "superseded": [_first_comment(t).get("database_id") for t in reviews[:-1]],
    }
    return summary, records


def claude_finding_comments(
    threads: list[dict[str, Any]], repo_files: Iterable[str] = ()
) -> list[dict[str, Any]]:
    """Every finding of EVERY finished Claude review, as flat comment objects.

    For mining, not fixing: unlike ``parse_claude_reviews`` this keeps older
    reviews (each reviewed different code, so each holds distinct findings) and
    ignores answers. In-progress versions never qualify (``is_claude_review``).
    The unsplit parent comment is not emitted. Ids are ``claude:<comment>:<n>``.
    """
    by_name = _basename_index(repo_files)
    out: list[dict[str, Any]] = []
    for review in sorted((t for t in threads if is_claude_review(t)), key=_order):
        comment = _first_comment(review)
        for n, finding in enumerate(split_findings(comment.get("body") or ""), start=1):
            record = _record("", finding, comment, current=True, by_name=by_name)
            out.append(
                {
                    "comment_id": f"{ID_PREFIX}{comment.get('database_id')}:{n}",
                    "author": f"{CLAUDE_LOGIN}[bot]",
                    "body": finding.body,
                    "path": record["path"],
                    "line": record["line"],
                    "is_bot": True,
                    "role": "finding",
                    "disposition": "unknown",
                    "title": finding.title,
                    "severity": finding.severity,
                }
            )
    return out
