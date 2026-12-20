"""Shared fakes and builders for the review_rounds test modules."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

# ---------------------------------------------------------------------------
# Fake GhCLI transport
# ---------------------------------------------------------------------------


def _proc(returncode: int = 0, stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class FakeGhTransport:
    """Queue-based fake for GhCLI.  Tests push scripted responses per verb."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.responses: dict[str, list[SimpleNamespace]] = {}

    def __call__(self, cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        self.calls.append(list(cmd))
        if not cmd or cmd[0] != "gh":
            raise AssertionError(f"non-gh command: {cmd!r}")
        return self._dispatch(cmd)

    def _dispatch(self, cmd: list[str]) -> SimpleNamespace:
        if cmd[:3] == ["gh", "api", "graphql"]:
            return self._pop("graphql", default=_proc(stdout='{"data":{}}'))
        if cmd[:2] == ["gh", "api"]:
            # REST paginated — default: one empty page
            return self._pop("api", default=_proc(stdout="[[]]"))
        if cmd[:3] == ["gh", "repo", "view"]:
            return self._pop("repo_view", default=_proc(stdout="owner/testrepo\n"))
        if cmd[:3] == ["gh", "pr", "list"]:
            return self._pop("pr_list", default=_proc(stdout="[]"))
        raise AssertionError(f"unhandled gh call: {cmd!r}")

    def _pop(self, key: str, *, default: SimpleNamespace | None = None) -> SimpleNamespace:
        queue = self.responses.get(key)
        if queue:
            return queue.pop(0)
        if default is None:
            raise AssertionError(f"no scripted response for {key!r}")
        return default

    def push_graphql(self, data: dict[str, Any]) -> None:
        self.responses.setdefault("graphql", []).append(_proc(stdout=json.dumps({"data": data})))

    def push_api(self, pages: list[list[Any]]) -> None:
        """Push a paginated REST response as a list of pages (each a list)."""
        self.responses.setdefault("api", []).append(_proc(stdout=json.dumps(pages)))

    def push_graphql_error(self, message: str) -> None:
        body = json.dumps({"errors": [{"message": message}]})
        self.responses.setdefault("graphql", []).append(_proc(stdout=body))

    def push_api_error(self, message: str) -> None:
        self.responses.setdefault("api", []).append(_proc(returncode=1, stderr=message))

    def push_pr_list(self, numbers: list[int]) -> None:
        rows = [{"number": n} for n in numbers]
        self.responses.setdefault("pr_list", []).append(_proc(stdout=json.dumps(rows)))


def _new_gh(fake: FakeGhTransport) -> Any:
    """Build a real GhCLI backed by fake."""
    from core.gh_cli import GhCLI

    return GhCLI(run_func=fake)


# ---------------------------------------------------------------------------
# GraphQL fixture helpers for the new separate queries
# ---------------------------------------------------------------------------


def _reviews_response(
    nodes: list[dict[str, Any]],
    *,
    total: int | None = None,
    has_next: bool = False,
    cursor: str | None = None,
    title: str = "Test PR",
    commit_count: int | None = None,
) -> dict[str, Any]:
    """``commit_count`` None omits commits.totalCount, which reads as truncated."""
    if total is None:
        total = len(nodes)
    pull: dict[str, Any] = {"title": title}
    if commit_count is not None:
        pull["commits"] = {"totalCount": commit_count}
    return {
        "repository": {
            "pullRequest": {
                **pull,
                "reviews": {
                    "totalCount": total,
                    "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                    "nodes": nodes,
                },
            }
        }
    }


def _threads_response(
    nodes: list[dict[str, Any]],
    *,
    total: int | None = None,
    has_next: bool = False,
    cursor: str | None = None,
) -> dict[str, Any]:
    if total is None:
        total = len(nodes)
    return {
        "repository": {
            "pullRequest": {
                "reviewThreads": {
                    "totalCount": total,
                    "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                    "nodes": nodes,
                },
            }
        }
    }


def _bot_review(
    oid: str, *, submitted_at: str = "2024-01-01T00:00:00Z", body: str = ""
) -> dict[str, Any]:
    return {
        "author": {"login": "copilot-pull-request-reviewer[bot]", "__typename": "Bot"},
        "state": "COMMENTED",
        "submittedAt": submitted_at,
        "commit": {"oid": oid},
        "body": body,
    }


def _other_bot_review(
    oid: str,
    *,
    login: str = "github-code-quality",
    submitted_at: str = "2024-01-01T00:30:00Z",
    body: str = "",
) -> dict[str, Any]:
    return {
        "author": {"login": login, "__typename": "Bot"},
        "state": "COMMENTED",
        "submittedAt": submitted_at,
        "commit": {"oid": oid},
        "body": body,
    }


def _thread_node(
    thread_id: str,
    *,
    oid: str = "",
    path: str = "src/foo.py",
    line: int | None = 10,
    original_line: int | None = None,
    resolved: bool = False,
    outdated: bool = False,
    author_typename: str = "Bot",
    body: str = "Test comment",
    comment_total: int | None = None,
) -> dict[str, Any]:
    """Build a thread node for THREADS_QUERY (includes originalCommit)."""
    comment = {
        "author": {"login": "bot", "__typename": author_typename},
        "body": body,
        "databaseId": 1,
        "createdAt": "2024-01-01T00:00:00Z",
        "url": "https://example.com",
        # originalLine is on the comment node (PullRequestReviewComment), not the thread.
        "originalLine": line if original_line is None else original_line,
        "originalCommit": {"oid": oid} if oid else None,
    }
    nodes = [comment]
    return {
        "id": thread_id,
        "isResolved": resolved,
        "isOutdated": outdated,
        "path": path,
        "line": line,
        # originalLine is not a thread-level field; _complete_thread_comments derives
        # it from the first comment and sets it here.
        "comments": {
            "totalCount": comment_total if comment_total is not None else len(nodes),
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": nodes,
        },
    }


def _commit_page(items: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Build a REST commit page from [(sha, headline), ...]."""
    return [{"sha": sha, "commit": {"message": headline}} for sha, headline in items]


def _setup_pr(
    fake: FakeGhTransport,
    *,
    reviews: list[dict[str, Any]],
    threads: list[dict[str, Any]],
    commits: list[tuple[str, str]],
    review_total: int | None = None,
    thread_total: int | None = None,
    title: str = "Test PR",
) -> None:
    """Push the three calls needed for one PR: reviews graphql, threads graphql, commits REST."""
    fake.push_graphql(
        _reviews_response(reviews, total=review_total, title=title, commit_count=len(commits))
    )
    fake.push_graphql(_threads_response(threads, total=thread_total))
    fake.push_api([_commit_page(commits)])
