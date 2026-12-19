"""Shared fake gh runner and response builders for the github_assistant CLI tests.

Every test patches ``core.github.client`` (which cli.py's ``_gh()`` calls) to
return a ``GhCLI`` built on a recording fake run function. Then it drives
``github_assistant.cli.main`` with real argv and asserts on:

* the exact ``gh`` argv it produced (so bodies never leak to ``-F``, and no
  resolve mutation fires when a reply reported failure);
* stdout / exit code (the caller-visible surface).

Contract tests (``tests/agentic_cli_contract.py``,
``tests/cli_separator_contract.py``, ``tests/cli_no_subcommand_contract.py``)
cover the ``--agentic`` surface, ``--`` separator behaviour, and the bare-
invocation contract; they live in ``test_agentic.py`` and ``test_contracts.py``
in this directory.
"""

from __future__ import annotations

import contextlib
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from core.gh_cli import GhCLI


@dataclass
class RecordedCall:
    """One gh subprocess invocation captured by the fake runner.

    ``argv`` is the full command list (starts with 'gh'). ``input_text`` is
    the raw stdin payload — a body-file's contents for a REST POST/PATCH, or
    the ``{"query": ..., "variables": {...}}`` JSON for a GraphQL call. A
    passing test asserts on both, because "reply body arrived at gh" is not
    the same claim as "reply body arrived off the process argv".

    ``query_text`` is the GraphQL query string, pulled out of the stdin JSON
    for a ``gh api graphql --input -`` call. Assertions about which mutation
    ran use this field instead of scanning argv, since the query (and every
    variable, including a reply body) never appears there.
    """

    argv: list[str]
    input_text: str | None
    query_text: str
    returncode: int
    stdout: str
    stderr: str

    def all_text(self) -> str:
        """Everything a keyword match should see: argv + captured query body."""
        return "\n".join([*self.argv, self.query_text])


def _query_text_of(cmd: list[str], kwargs: dict[str, Any]) -> str:
    """Read the GraphQL query out of a ``gh api graphql --input -`` call's stdin JSON."""
    if cmd[:3] != ["gh", "api", "graphql"] or "--input" not in cmd:
        return ""
    try:
        payload = json.loads(kwargs.get("input") or "{}")
    except json.JSONDecodeError:
        return ""
    return str(payload.get("query", ""))


def graphql_variables_of(cmd: list[str], kwargs: dict[str, Any]) -> dict[str, Any]:
    """Read the GraphQL variables dict out of a ``gh api graphql --input -`` call's stdin JSON."""
    if cmd[:3] != ["gh", "api", "graphql"] or "--input" not in cmd:
        return {}
    try:
        payload = json.loads(kwargs.get("input") or "{}")
    except json.JSONDecodeError:
        return {}
    return dict(payload.get("variables") or {})


@dataclass
class FakeGhRunner:
    """Records every gh invocation and replays a scripted response for each.

    Responses are matched by an ``all-of`` list of substrings that must appear
    in the call's *text*, where text is the joined argv plus any GraphQL query
    body pulled in from a ``query=@tempfile`` reference. First registered match
    wins. A missing match raises: a silent success would look identical to a
    correctly stubbed call, which is exactly the bug this fake exists to catch.
    """

    responses: list[tuple[list[str], SimpleNamespace]] = field(default_factory=list)
    calls: list[RecordedCall] = field(default_factory=list)

    def add(
        self, keywords: list[str], *, returncode: int = 0, stdout: str = "", stderr: str = ""
    ) -> None:
        self.responses.append(
            (
                keywords,
                SimpleNamespace(
                    returncode=returncode,
                    stdout=stdout,
                    stderr=stderr,
                ),
            )
        )

    def __call__(self, cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        query_text = _query_text_of(cmd, kwargs)
        text = "\n".join([*cmd, query_text])
        for keywords, resp in self.responses:
            if all(kw in text for kw in keywords):
                self.calls.append(
                    RecordedCall(
                        argv=list(cmd),
                        input_text=kwargs.get("input"),
                        query_text=query_text,
                        returncode=resp.returncode,
                        stdout=resp.stdout,
                        stderr=resp.stderr,
                    )
                )
                return resp
        raise AssertionError(f"no fake response registered for gh call: {cmd!r}")


def _install_client(fake: FakeGhRunner):
    """Patch ``client()`` where cli_app.py imported it, so every _gh() call uses ours."""
    gh = GhCLI(run_func=fake, scrub_github_token=False)
    return patch("github_assistant.cli_app.client", return_value=gh)


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    """Invoke main(argv) and capture (rc, stdout, stderr)."""
    from github_assistant import cli as cli_module

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_module.main(argv)
    return rc, out.getvalue(), err.getvalue()


#: The account gh is authenticated as in these tests. A run marker counts as
#: prior work only when this account wrote it.
ACTOR = "dancing-bot"


def _viewer_response(login: str = ACTOR) -> SimpleNamespace:
    payload = {"data": {"viewer": {"login": login}}}
    return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")


def _thread_chain_response(comments: list[str | tuple[str, str]]) -> SimpleNamespace:
    """Shape the graphql thread-comments query returns.

    Each entry is a body (authored by a reviewer, "someone") or an
    ``(author, body)`` pair.
    """
    pairs = [c if isinstance(c, tuple) else ("someone", c) for c in comments]
    data = {
        "data": {
            "node": {
                "comments": {
                    "totalCount": len(pairs),
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {
                            "databaseId": i,
                            "author": {"login": a, "__typename": "User"},
                            "body": b,
                            "createdAt": "2026-01-01T00:00:00Z",
                            "url": "https://x/y",
                        }
                        for i, (a, b) in enumerate(pairs)
                    ],
                }
            }
        }
    }
    return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")


def _posted_body(fake) -> str:
    """The body string the reply mutation sent, via its stdin JSON variables."""
    call = next(c for c in fake.calls if "addPullRequestReviewThreadReply" in c.all_text())
    payload = json.loads(call.input_text or "{}")
    return str((payload.get("variables") or {})["body"])


def _reply_success_response(
    comment_id: str = "IC_kwABC", url: str = "https://x/c/1"
) -> SimpleNamespace:
    payload = {
        "data": {"addPullRequestReviewThreadReply": {"comment": {"id": comment_id, "url": url}}}
    }
    return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")


def _resolve_success_response(thread_id: str = "PRT_kwABC") -> SimpleNamespace:
    payload = {"data": {"resolveReviewThread": {"thread": {"id": thread_id, "isResolved": True}}}}
    return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")


def _reply(fake, body: str, *extra: str):
    with TemporaryDirectory() as td:
        body_path = Path(td) / "reply.md"
        body_path.write_text(body, encoding="utf-8")
        with _install_client(fake):
            return _run_cli(
                ["threads", "reply", "--thread", "PRT_kwABC", "--body-file", str(body_path), *extra]
            )


def _threads_page(total: int, node_ids: list[str]) -> str:
    nodes = [
        {
            "id": i,
            "isResolved": False,
            "isOutdated": False,
            "path": "a.py",
            "line": 1,
            "comments": {
                "totalCount": 1,
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "databaseId": n,
                        "author": {"login": "rev", "__typename": "User"},
                        "body": "b",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "url": "u",
                    }
                ],
            },
        }
        for n, i in enumerate(node_ids, start=1)
    ]
    return json.dumps(
        {
            "data": {
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {
                            "totalCount": total,
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": nodes,
                        }
                    }
                }
            }
        }
    )
