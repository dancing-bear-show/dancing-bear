"""Shared fixture builders for the Copilot overview parser test modules."""

from __future__ import annotations

from core.copilot_overview import OVERVIEW_MARKER

ZWSP = "​"


_ICONS = "https://github.githubassets.com/static/images/icons/copilot-code-review"


def _badge(severity: str) -> str:
    """The severity badge exactly as GitHub renders it in a real overview.

    Two <source> children and a fully-attributed <img>, not a bare
    `<img alt=...>`: the fixtures must be no cleaner than real input, or the
    suite pins an assumption instead of the behaviour.
    """
    level = severity.lower()
    return (
        f'<picture><source media="(prefers-color-scheme: dark)" '
        f'srcset="{_ICONS}/{level}-v2-dark.svg">'
        f'<source media="(prefers-color-scheme: light)" '
        f'srcset="{_ICONS}/{level}-v2-light.svg">'
        f'<img src="{_ICONS}/{level}-v2-light.png" alt="{severity} severity" '
        f'width="62" height="18" align="texttop"></picture>'
    )


def _linked(anchor: str, title: str, severity: str = "High") -> str:
    return f"- {_badge(severity)} [{title}](#discussion_r{anchor}) · New"


def _body(*sections: str, claimed: int = 1) -> str:
    return "\n".join(
        [
            OVERVIEW_MARKER,
            "",
            "## Copilot review overview",
            "",
            f"**Findings:** {claimed} <picture></picture>",
            "",
            *sections,
        ]
    )


def _section(name: str, count: int, *lines: str) -> str:
    return "\n".join(
        [
            "<details open>",
            f"<summary><strong>{name} ({count})</strong></summary>",
            "",
            *lines,
            "</details>",
        ]
    )


def _unlinked(
    title: str, path: str, line: int, severity: str = "Medium", text: str = "The finding body."
) -> str:
    """An inline finding: no anchor, nested details, ZWSP-injected path."""
    zwsp_path = path.replace("/", f"/{ZWSP}")
    return "\n".join(
        [
            "<details>",
            f"<summary>{_badge(severity)} {title}</summary>",
            "",
            f"`{zwsp_path}:{line}`",
            "",
            text,
            "</details>",
        ]
    )


def _review(
    body: str,
    *,
    review_id: int = 1,
    author: str = "copilot-pull-request-reviewer",
    author_kind: str = "bot",
    submitted_at: str = "2026-09-23T00:00:00Z",
) -> dict:
    return {
        "review_id": review_id,
        "author": author,
        "author_kind": author_kind,
        "state": "COMMENTED",
        "submitted_at": submitted_at,
        "body": body,
    }


def _thread(thread_id: str, *database_ids: int, resolved: bool = False) -> dict:
    return {
        "thread_id": thread_id,
        "is_resolved": resolved,
        "path": "src/foo.py",
        "line": 1,
        "comments": [{"database_id": d, "author": "bot", "body": ""} for d in database_ids],
    }
