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
from dataclasses import dataclass
from typing import Any

from core.copilot_overview import classify_repo_path, file_id, strip_zwsp
from core.github.authors import normalize_login

#: Login of the Claude GitHub app, ``[bot]`` suffix stripped.
CLAUDE_LOGIN = "claude"

#: Prefix of every finding id this module emits.
ID_PREFIX = "claude:"

#: The app rewrites one comment in place while it works; only the final
#: version opens with this.
_FINISHED = re.compile(r"Claude finished\b")

_SEVERITY = {"🔴": "High", "🟠": "High", "🟡": "Medium", "🟢": "Low"}
_HEADING = re.compile(r"^#{2,4}\s+(.*?)\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_ITEM = re.compile(r"^(?:\d+[.)]|[-*])\s+(.*)$")
_BOLD_TITLE = re.compile(r"^\*\*(.+?)\*\*\s*(.*)$")
#: A heading that names a group of findings rather than one finding.
_GROUP_TITLE = re.compile(
    r"^(minor|nits?|nice[- ]to[- ]haves?|suggestions?|blocking|issues|other)\b", re.IGNORECASE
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


class _Scan:
    """Line-oriented walk; fenced code is carried as body, never parsed."""

    def __init__(self) -> None:
        self.findings: list[ClaudeFinding] = []
        self.current: ClaudeFinding | None = None
        self.group: tuple[str, str] | None = None  # (severity, section) of a list heading
        self.in_fence = False

    def _close(self) -> None:
        if self.current is not None:
            self.findings.append(self.current)
        self.current = None

    def _heading(self, text: str) -> None:
        self._close()
        self.group = None
        severity, title = _severity_of(text)
        if severity is None:
            return  # "✅ Looks good", "Review of PR #N": not findings
        if _GROUP_TITLE.match(title):
            self.group = (severity, title)
            return
        self.current = ClaudeFinding(title, severity, title, [])

    def _structural(self, raw: str) -> bool:
        """Handle a line that opens or closes a finding; False if it is body."""
        if raw.strip() == "---":
            self._close()
            self.group = None
            return True
        heading = _HEADING.match(raw)
        if heading:
            self._heading(heading.group(1))
            return True
        item = _ITEM.match(raw)
        if self.group is not None and item:
            self._close()
            title, rest = _item_title(item.group(1))
            severity, section = self.group
            self.current = ClaudeFinding(title, severity, section, [rest])
            return True
        return False

    def line(self, raw: str) -> None:
        if _FENCE.match(raw):
            self.in_fence = not self.in_fence
        elif not self.in_fence and self._structural(raw):
            return
        if self.current is not None:
            self.current.body_lines.append(raw)

    def done(self) -> list[ClaudeFinding]:
        self._close()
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


def _answered_by(entry: dict[str, Any], others: list[dict[str, Any]]) -> dict[str, Any] | None:
    """First human issue comment after this review that is not a re-trigger.

    That is the termination rule: once the author (or this workflow, posting
    as the author) has answered, a re-run reports the findings instead of
    fixing and replying to them again.
    """
    created = _first_comment(entry).get("created_at") or ""
    for other in others:
        if other.get("author_kind") != "human":
            continue
        comment = _first_comment(other)
        if (comment.get("created_at") or "") <= created:
            continue
        if _TRIGGER.match(comment.get("body") or ""):
            continue
        return comment
    return None


def empty_summary() -> dict[str, Any]:
    """The ``claude_review`` block for a PR the Claude app never reviewed."""
    return {
        "present": False,
        "comment_id": None,
        "created_at": None,
        "url": None,
        "answered": False,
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
    and is listed under ``superseded`` by comment id. An answered review's
    findings carry ``current: false``: reported, never re-dispatched.
    """
    reviews = sorted((t for t in threads if is_claude_review(t)), key=_order)
    if not reviews:
        return empty_summary(), {}

    newest = reviews[-1]
    comment = _first_comment(newest)
    issue_comments = sorted((t for t in threads if t.get("source") == "issue-comment"), key=_order)
    answer = _answered_by(newest, issue_comments)
    by_name = _basename_index(repo_files)

    findings = {
        f"{ID_PREFIX}{comment.get('database_id')}:{n}": finding
        for n, finding in enumerate(split_findings(comment.get("body") or ""), start=1)
    }
    records = {
        fid: _record(fid, finding, comment, current=answer is None, by_name=by_name)
        for fid, finding in findings.items()
    }
    summary = {
        "present": True,
        "comment_id": comment.get("database_id"),
        "created_at": comment.get("created_at"),
        "url": comment.get("url"),
        "answered": answer is not None,
        "answered_by": (answer or {}).get("url"),
        "findings": list(records),
        "superseded": [_first_comment(t).get("database_id") for t in reviews[:-1]],
    }
    return summary, records
