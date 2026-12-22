"""A fake ``subprocess.run`` for GhCLI that answers like gh and records every call.

GraphQL calls (``gh api graphql --input -``) and REST POSTs
(``gh api --method POST <path> --input -``) both send their request body as
JSON on stdin. The fake parses that JSON off ``kwargs["input"]`` and exposes
each field via ``call.fields``/``call.value()`` — tagged ``"-F"`` for a
non-string (int/bool) value and ``"-f"`` for a string, mirroring the old
argv-flag convention — so existing assertions about *how* a value was sent
keep working: they now mean "was in the stdin JSON", never argv. GraphQL
calls additionally expose the query text via ``call.query``. ``search_prs``
and other argv-flag calls are unaffected and still send their fields as
``-f``/``-F`` argv pairs, which are parsed as before.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from subprocess import CompletedProcess
from typing import Any

from core.gh_cli import GhCLI
from core.github import fetch_review_threads
from core.github.threads import COMMENT_PAGE, THREAD_PAGE

__all__ = [
    "FakeGh",
    "GhCall",
    "PagingGitHub",
    "_fetch",
    "_review",
    "_thread",
    "comment_node",
    "ok",
    "paged",
]


@dataclass
class GhCall:
    argv: list[str]
    query: str = ""
    #: name -> (flag, value) for every -f/-F pair other than ``query``.
    fields: dict[str, tuple[str, str]] = field(default_factory=dict)
    input: str | None = None
    env: dict[str, str] | None = None
    timeout: float | None = None

    def value(self, name: str) -> str | None:
        got = self.fields.get(name)
        return got[1] if got else None


def _stdin_json(kwargs: dict[str, Any]) -> dict[str, Any]:
    return json.loads(kwargs.get("input") or "{}")


def _as_field(val: Any, *, typed: bool) -> tuple[str, str]:
    """Render a JSON value as the (flag, text) pair older assertions expect.

    Strings read as ``-f``. Non-strings read as ``-F`` when ``typed`` (REST
    POST, where line must stay an int) and as ``-f`` otherwise (GraphQL
    variables), so call.value()/call.fields keep meaning "was sent" — now
    against the stdin JSON rather than argv.
    """
    if isinstance(val, str):
        return "-f", val
    return ("-F" if typed else "-f"), json.dumps(val)


def _parse_argv_fields(call: GhCall, argv: list[str]) -> None:
    """Legacy transport: -f/-F pairs in argv, query possibly via @tempfile."""
    pairs = pairwise(argv)
    for flag, arg in pairs:
        if flag not in ("-f", "-F"):
            continue
        key, _, val = arg.partition("=")
        if key != "query":
            call.fields[key] = (flag, val)
        elif flag == "-F" and val.startswith("@"):
            with open(val[1:], encoding="utf-8") as fh:
                call.query = fh.read()
        else:
            call.query = val


def parse_call(argv: list[str], kwargs: dict[str, Any]) -> GhCall:
    call = GhCall(
        argv=list(argv),
        input=kwargs.get("input"),
        env=kwargs.get("env"),
        timeout=kwargs.get("timeout"),
    )
    stdin_body = "--input" in argv
    if stdin_body and argv[:3] == ["gh", "api", "graphql"]:
        # {"query": ..., "variables": {...}} on stdin.
        payload = _stdin_json(kwargs)
        call.query = payload.get("query", "")
        for key, val in (payload.get("variables") or {}).items():
            call.fields[key] = _as_field(val, typed=False)
    elif stdin_body and "--method" in argv and "POST" in argv:
        # REST POST fields on stdin: {"body": ..., "line": 12, ...}.
        for key, val in _stdin_json(kwargs).items():
            call.fields[key] = _as_field(val, typed=True)
    else:
        _parse_argv_fields(call, argv)
    return call


def ok(payload: Any, returncode: int = 0, stderr: str = "") -> CompletedProcess[str]:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return CompletedProcess(args=[], returncode=returncode, stdout=text, stderr=stderr)


class FakeGh:
    """Callable standing in for ``subprocess.run``; ``handler(call)`` answers."""

    def __init__(self, handler: Callable[[GhCall], CompletedProcess[str]]) -> None:
        self.handler = handler
        self.calls: list[GhCall] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> CompletedProcess[str]:
        call = parse_call(argv, kwargs)
        self.calls.append(call)
        return self.handler(call)

    def graphql_calls(self, needle: str) -> list[GhCall]:
        return [c for c in self.calls if needle in c.query]


def paged(
    items: list[Any], size: int, after: str | None, prefix: str
) -> tuple[list[Any], dict[str, Any]]:
    """Slice ``items`` like a GraphQL connection with cursors ``<prefix><offset>``."""
    start = int(after[len(prefix) :]) if after else 0
    chunk = items[start : start + size]
    end = start + len(chunk)
    return chunk, {
        "hasNextPage": end < len(items),
        "endCursor": f"{prefix}{end}" if chunk else None,
    }


def comment_node(
    i: int, login: str = "rev", typename: str = "User", body: str | None = None
) -> dict[str, Any]:
    return {
        "databaseId": 1000 + i,
        "author": {"login": login, "__typename": typename},
        "body": body if body is not None else f"comment {i}",
        "createdAt": f"2026-09-23T00:{i // 60:02d}:{i % 60:02d}Z",
        "url": f"https://example.invalid/c{i}",
    }


def _thread(i: int, comments: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    node = {
        "id": f"PRRT_{i}",
        "isResolved": False,
        "isOutdated": False,
        "isCollapsed": False,
        "path": f"src/f{i}.py",
        "line": i,
        "startLine": None,
        "diffSide": "RIGHT",
        "_all_comments": comments,
    }
    node.update(extra)
    return node


class PagingGitHub:
    """Answers GraphQL thread queries and REST list endpoints with real paging."""

    def __init__(
        self,
        threads: list[dict[str, Any]],
        reviews: list[dict[str, Any]] | None = None,
        issue_comments: list[dict[str, Any]] | None = None,
        rest_page: int = 30,
    ) -> None:
        self.threads = threads
        self.reviews = reviews or []
        self.issue_comments = issue_comments or []
        self.rest_page = rest_page

    def _comments_conn(self, thread: dict[str, Any], after: str | None) -> dict[str, Any]:
        nodes, info = paged(thread["_all_comments"], COMMENT_PAGE, after, "c")
        return {"totalCount": len(thread["_all_comments"]), "pageInfo": info, "nodes": nodes}

    def _rest(self, items: list[dict[str, Any]], argv: list[str]):
        pages = [items[i : i + self.rest_page] for i in range(0, len(items), self.rest_page)] or [
            []
        ]
        if "--paginate" not in argv:
            # What gh does without --paginate: the first page only.
            pages = pages[:1]
        if "--slurp" in argv:
            return ok(pages)
        return ok([x for p in pages for x in p])

    def __call__(self, call: GhCall):
        argv = call.argv
        if "graphql" in argv and "reviewThreads" in call.query:
            nodes, info = paged(self.threads, THREAD_PAGE, call.value("after"), "t")
            out = []
            for t in nodes:
                node = {k: v for k, v in t.items() if k != "_all_comments"}
                node["comments"] = self._comments_conn(t, None)
                out.append(node)
            conn = {"totalCount": len(self.threads), "pageInfo": info, "nodes": out}
            return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})
        if "graphql" in argv and "node(id:" in call.query:
            thread = next(t for t in self.threads if t["id"] == call.value("id"))
            return ok(
                {"data": {"node": {"comments": self._comments_conn(thread, call.value("after"))}}}
            )
        if argv[:2] == ["gh", "api"] and any(a.endswith("/reviews") for a in argv):
            return self._rest(self.reviews, argv)
        if argv[:2] == ["gh", "api"] and any(a.endswith("/comments") for a in argv):
            return self._rest(self.issue_comments, argv)
        raise AssertionError(f"unexpected gh call: {argv}")


def _fetch(github: PagingGitHub):
    fake = FakeGh(github)
    doc, raw = fetch_review_threads(GhCLI(run_func=fake), "o", "r", 7)
    return doc, raw, fake


def _review(
    i: int, login: str = "someone", user_type: str = "User", body: str | None = None
) -> dict[str, Any]:
    return {
        "id": 5000 + i,
        "user": {"login": login, "type": user_type},
        "body": body if body is not None else f"review {i}",
        "state": "COMMENTED",
        "submitted_at": f"2026-09-{1 + i // 24:02d}T{i % 24:02d}:00:00Z",
        "html_url": f"https://x/r{i}",
    }
