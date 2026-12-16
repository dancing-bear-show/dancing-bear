"""Fetch every review comment on a pull request, from all three surfaces.

GitHub spreads PR review feedback across three APIs, and each call site that
re-derived "get the threads" by hand got a different subset wrong:

1. GraphQL ``reviewThreads`` — inline threads, with resolution state and the
   only id ``resolveReviewThread`` accepts.
2. REST ``pulls/{n}/reviews`` — top-level review bodies. They belong to no
   thread, and Copilot puts its overview there.
3. REST ``issues/{n}/comments`` — PR-level conversation.

Pagination is enforced at every level. A truncated fetch looks identical to a
clean one, and what goes missing is always the tail: the newest reviews, and
the latest comments in a thread, which are the ones carrying a human's
correction or an "already fixed" note.

The output shape is the ``threads.json`` contract documented in
``workflows/shared/pr-review-threads.yaml``; ``core.copilot_overview`` and the
triage stages consume it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from core.gh_cli import GhCLI, GhError

from .authors import classify_author

THREAD_PAGE = 100
COMMENT_PAGE = 50
#: Hard ceiling on pages per connection: a cursor bug must fail, not spin.
MAX_PAGES = 1000

_COMMENT_FIELDS = (
    "databaseId author { login __typename } body createdAt url originalLine originalCommit { oid }"
)

THREADS_QUERY = f"""
query($owner: String!, $name: String!, $pr: Int!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $pr) {{
      reviewThreads(first: {THREAD_PAGE}, after: $after) {{
        totalCount
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          id isResolved isOutdated isCollapsed
          path line startLine diffSide
          comments(first: {COMMENT_PAGE}) {{
            totalCount
            pageInfo {{ hasNextPage endCursor }}
            nodes {{ {_COMMENT_FIELDS} }}
          }}
        }}
      }}
    }}
  }}
}}
"""

THREAD_STATE_QUERY = f"""
query($owner: String!, $name: String!, $pr: Int!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $pr) {{
      reviewThreads(first: {THREAD_PAGE}, after: $after) {{
        totalCount
        pageInfo {{ hasNextPage endCursor }}
        nodes {{ id isResolved }}
      }}
    }}
  }}
}}
"""

THREAD_COMMENTS_QUERY = f"""
query($id: ID!, $after: String) {{
  node(id: $id) {{
    ... on PullRequestReviewThread {{
      comments(first: {COMMENT_PAGE}, after: $after) {{
        totalCount
        pageInfo {{ hasNextPage endCursor }}
        nodes {{ {_COMMENT_FIELDS} }}
      }}
    }}
  }}
}}
"""


def next_cursor(page_info: Any, previous: str | None, what: str) -> str | None:
    """Return the cursor for the next page, or None when the connection is done.

    Raises when ``hasNextPage`` is true but the cursor is missing or unchanged:
    re-requesting the same page would either loop forever or silently stop
    short, and both read as a complete result.
    """
    if not isinstance(page_info, dict) or not page_info.get("hasNextPage"):
        return None
    cursor = page_info.get("endCursor")
    if not cursor or cursor == previous:
        raise GhError(f"{what}: hasNextPage is true but endCursor did not advance ({cursor!r})")
    return str(cursor)


def dig(data: Any, *keys: str, what: str) -> Any:
    """Walk ``keys`` into ``data``, raising a GhError naming ``what`` on a gap."""
    cur = data
    for key in keys:
        if not isinstance(cur, dict) or cur.get(key) is None:
            raise GhError(f"{what}: response has no {'.'.join(keys)}")
        cur = cur[key]
    return cur


def paginate_connection(
    gh: GhCLI,
    query: str,
    variables: dict[str, Any],
    path: tuple[str, ...],
    *,
    what: str,
    after: str | None = None,
    parent_what: str | None = None,
    on_page: Callable[[Any], None] | None = None,
) -> tuple[list[dict[str, Any]], Any]:
    """Page one GraphQL connection to exhaustion; return (nodes, raw totalCount).

    ``variables`` gets an ``after`` cursor per request. ``path`` walks from the
    response to the connection; ``what`` names it in errors. When ``on_page`` is
    given, ``path[:-1]`` is walked first (errors name ``parent_what``) and that
    parent object is handed to ``on_page`` for every page. ``totalCount`` comes
    back exactly as the last page reported it: callers own coercion and
    whether a count mismatch truncates or raises. Raises GhError on a missing
    path, a stalled cursor, or more than ``MAX_PAGES`` pages.
    """
    nodes: list[dict[str, Any]] = []
    total: Any = None
    cursor = after
    for _ in range(MAX_PAGES):
        data = gh.graphql_checked(query, {**variables, "after": cursor})
        if on_page is None:
            conn = dig(data, *path, what=what)
        else:
            parent = dig(data, *path[:-1], what=parent_what or what)
            on_page(parent)
            conn = dig(parent, path[-1], what=what)
        nodes.extend(conn.get("nodes") or [])
        total = conn.get("totalCount")
        cursor = next_cursor(conn.get("pageInfo"), cursor, what)
        if cursor is None:
            return nodes, total
    raise GhError(f"{what}: exceeded {MAX_PAGES} pages")


def _page_thread_comments(
    gh: GhCLI, thread_id: str, after: str | None
) -> tuple[list[dict[str, Any]], int | None]:
    """Fetch the comments of one thread starting after ``after``.

    Returns (comment nodes, totalCount). totalCount is None when GitHub's
    response omitted it — callers must not treat that as "reported 0"; a
    missing count on an otherwise-empty page must not read as confirmed empty.
    """
    nodes, raw_total = paginate_connection(
        gh,
        THREAD_COMMENTS_QUERY,
        {"id": thread_id},
        ("node", "comments"),
        what=f"thread {thread_id} comments",
        after=after,
    )
    return nodes, int(raw_total) if raw_total is not None else None


def fetch_thread_comments(gh: GhCLI, thread_id: str) -> list[dict[str, Any]]:
    """Return every comment in one review thread, normalised.

    Used to check idempotency markers before replying: the whole chain, not the
    latest comment, because a reviewer may have replied after our last run.

    Raises when GitHub reports more comments than came back, or omits the
    count entirely. An incomplete chain can hide this run's earlier reply,
    and the caller would then post a duplicate — so a short or unreported
    chain must fail, not read as "no marker".
    """
    nodes, total = _page_thread_comments(gh, thread_id, None)
    if total is None or len(nodes) != total:
        raise GhError(f"thread {thread_id} comments: fetched {len(nodes)} of {total} reported")
    return [_comment(n, thread_id) for n in nodes]


def fetch_raw_threads(
    gh: GhCLI, owner: str, repo: str, pr: int
) -> tuple[list[dict[str, Any]], bool]:
    """Return every GraphQL review-thread node, with every comment inlined.

    Pages the thread connection, then pages each thread's comments beyond the
    first ``COMMENT_PAGE``. Returns (nodes, truncated) where truncated means a
    count GitHub reported did not match what was collected.
    """
    threads, reported_total = paginate_connection(
        gh,
        THREADS_QUERY,
        {"owner": owner, "name": repo, "pr": int(pr)},
        ("repository", "pullRequest", "reviewThreads"),
        what=f"PR #{pr} threads",
    )

    truncated = _count_disagrees(len(threads), reported_total)
    for node in threads:
        # Evaluate the completion first: `or` would short-circuit it once
        # truncated is already set, leaving later threads' comments unpaged.
        thread_short = _complete_thread_comments(gh, node)
        truncated = thread_short or truncated
    return threads, truncated


def _count_disagrees(collected: int, reported: Any) -> bool:
    """True when a reported totalCount is missing or differs from what came back.

    A missing count is not "trust the nodes we got": it is a response GitHub
    did not fully describe, and fails closed the same as a count that
    disagrees. An explicit 0 is a real count, never a stand-in for "unknown".
    """
    return reported is None or collected != int(reported)


def _complete_thread_comments(gh: GhCLI, node: dict[str, Any]) -> bool:
    """Page one thread's remaining comments into ``node``; return True if short.

    Also derives ``originalLine`` on the thread node from the first comment,
    since the GitHub schema exposes ``originalLine`` on ``PullRequestReviewComment``
    rather than on ``PullRequestReviewThread``.
    """
    comments = node.get("comments") or {}
    nodes = list(comments.get("nodes") or [])
    more = next_cursor(comments.get("pageInfo"), None, f"thread {node.get('id')} comments")
    if more is not None:
        extra, _ = _page_thread_comments(gh, str(node["id"]), more)
        nodes.extend(extra)
    node["comments"] = {"totalCount": comments.get("totalCount"), "nodes": nodes}
    # Derive originalLine from the first comment: the GitHub schema puts it on
    # PullRequestReviewComment, not PullRequestReviewThread.
    if nodes:
        node["originalLine"] = nodes[0].get("originalLine")
    return _count_disagrees(len(nodes), comments.get("totalCount"))


def fetch_thread_states(
    gh: GhCLI, owner: str, repo: str, pr: int
) -> tuple[list[dict[str, Any]], bool]:
    """Return every thread's ``id``/``isResolved``, without fetching any comments.

    Same pagination and truncation contract as ``fetch_raw_threads`` (paginate
    the thread connection, flag ``truncated`` on a count mismatch), but the
    query never requests a thread's comment connection, so there is no
    per-thread comment pagination to perform. Callers that only need
    resolution state — ``threads state``'s post-mutation verification — get an
    O(pages-of-threads) fetch instead of an O(threads) one.
    """
    truncated = False
    threads, raw_total = paginate_connection(
        gh,
        THREAD_STATE_QUERY,
        {"owner": owner, "name": repo, "pr": int(pr)},
        ("repository", "pullRequest", "reviewThreads"),
        what=f"PR #{pr} thread states",
    )
    reported_total = int(raw_total) if raw_total is not None else None
    if reported_total is None or len(threads) != reported_total:
        truncated = True
    return threads, truncated


def _comment(node: dict[str, Any], thread_id: str | None = None) -> dict[str, Any]:
    # The threads.json contract promises every comment a database id, and
    # review-fix-threads matches comments by it; a null id from GraphQL
    # would serialize silently and break that matching downstream, so fail
    # the fetch now, the same as _rest_entry already does for REST items.
    database_id = node.get("databaseId")
    if database_id is None:
        raise GhError(
            f"thread {thread_id} comment has no databaseId; cannot give it a stable identity"
        )
    author = node.get("author") or {}
    return {
        "author": author.get("login") or "",
        "author_kind": classify_author(author.get("login"), typename=author.get("__typename")),
        "body": node.get("body") or "",
        "created_at": node.get("createdAt"),
        "url": node.get("url"),
        "database_id": database_id,
    }


def _graphql_entry(node: dict[str, Any]) -> dict[str, Any]:
    thread_id = node.get("id")
    comments = [_comment(c, thread_id) for c in (node.get("comments") or {}).get("nodes") or []]
    opening = comments[0] if comments else {}
    latest = comments[-1] if comments else {}
    return {
        "thread_id": node.get("id"),
        "source": "graphql-thread",
        "author_kind": opening.get("author_kind", "human"),
        "author": opening.get("author", ""),
        "is_resolved": bool(node.get("isResolved")),
        "is_outdated": bool(node.get("isOutdated")),
        "path": node.get("path"),
        # GitHub returns line: null for outdated threads. Carry it through;
        # never invent one.
        "line": node.get("line"),
        "comments": comments,
        "opening_body": opening.get("body", ""),
        "latest_author_kind": latest.get("author_kind", "human"),
    }


def _rest_author(item: dict[str, Any]) -> tuple[str, str]:
    user = item.get("user") or {}
    login = user.get("login") or ""
    return login, classify_author(login, user_type=user.get("type"))


def _rest_entry(item: dict[str, Any], source: str) -> dict[str, Any]:
    # A REST entry has no thread_id, so its database_id is its only stable
    # identity: review-fix-threads looks it up by comments[0].database_id and
    # halts when it is missing. Fail the fetch rather than emit one silently.
    if item.get("id") is None:
        raise GhError(f"{source} item has no id; cannot give it a stable identity")
    login, kind = _rest_author(item)
    comment = {
        "author": login,
        "author_kind": kind,
        "body": item.get("body") or "",
        "created_at": item.get("submitted_at") or item.get("created_at"),
        # The Claude app edits its comment in place while it works, so its
        # created_at is when the spinner appeared; updated_at is when it finished.
        "updated_at": item.get("updated_at"),
        "url": item.get("html_url"),
        "database_id": item.get("id"),
    }
    return {
        # REST items are not review threads: resolveReviewThread cannot act on
        # them, so they carry no thread_id and downstream stages must skip them.
        "thread_id": None,
        "source": source,
        "author_kind": kind,
        "author": login,
        "is_resolved": False,
        "is_outdated": False,
        "path": None,
        "line": None,
        "comments": [comment],
        "opening_body": comment["body"],
        "latest_author_kind": kind,
    }


def _review_body(item: dict[str, Any]) -> dict[str, Any]:
    login, kind = _rest_author(item)
    return {
        "review_id": item.get("id"),
        "author": login,
        "author_kind": kind,
        "state": item.get("state"),
        "submitted_at": item.get("submitted_at"),
        # Verbatim: core.copilot_overview parses this HTML. Never tidy it.
        "body": item.get("body") or "",
    }


def build_threads_doc(
    *,
    owner: str,
    repo: str,
    pr: int,
    raw_threads: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
    issue_comments: list[dict[str, Any]],
    truncated: bool = False,
) -> dict[str, Any]:
    """Normalise the three sources into the ``threads.json`` document."""
    with_body = [r for r in reviews if (r.get("body") or "").strip()]
    entries = [_graphql_entry(n) for n in raw_threads]
    entries += [_rest_entry(r, "review-body") for r in with_body]
    entries += [_rest_entry(c, "issue-comment") for c in issue_comments]

    resolvable = [e for e in entries if e["thread_id"]]
    counts = {
        "total": len(entries),
        # Resolution state only exists for real threads; REST entries would
        # otherwise inflate "unresolved" with things nobody can resolve.
        "unresolved": sum(1 for e in resolvable if not e["is_resolved"]),
        "resolved": sum(1 for e in resolvable if e["is_resolved"]),
        "outdated": sum(1 for e in resolvable if e["is_outdated"]),
        "bot": sum(1 for e in entries if e["author_kind"] == "bot"),
        "human": sum(1 for e in entries if e["author_kind"] == "human"),
    }
    return {
        "pr_number": str(pr),
        "repo": f"{owner}/{repo}",
        "counts": counts,
        "truncated": truncated,
        "threads": entries,
        "review_bodies": [_review_body(r) for r in with_body],
    }


# ---------------------------------------------------------------------------
# PR reviews query (for bot-round detection in review-rounds).
# ---------------------------------------------------------------------------

_REVIEW_PAGE = 100

PR_REVIEWS_QUERY = f"""
query($owner: String!, $name: String!, $pr: Int!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $pr) {{
      title
      commits {{ totalCount }}
      reviews(first: {_REVIEW_PAGE}, after: $after) {{
        totalCount
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          author {{ login __typename }}
          state
          submittedAt
          commit {{ oid }}
          body
        }}
      }}
    }}
  }}
}}
"""


@dataclass(frozen=True)
class PRReviews:
    """Every review on one PR, plus the PR facts fetched alongside them.

    ``commit_count`` is GitHub's own count of the PR's commits, so a caller
    listing commits another way can count-check its result against it.
    """

    nodes: list[dict[str, Any]] = field(default_factory=list)
    title: str = ""
    commit_count: int | None = None
    truncated: bool = False


def fetch_pr_reviews(
    gh: GhCLI,
    owner: str,
    repo: str,
    pr: int,
) -> PRReviews:
    """Fetch every review node for a PR, including author __typename and commit oid.

    Raises on API failure. Count-checks the reviews connection: ``truncated``
    is True when GitHub reports more reviews than were fetched.
    """
    pr_title = ""
    commit_count: int | None = None

    def _note_pull(pull: Any) -> None:
        nonlocal pr_title, commit_count
        pr_title = pr_title or (pull.get("title") or "")
        commits = pull.get("commits")
        if (
            commit_count is None
            and isinstance(commits, dict)
            and isinstance(commits.get("totalCount"), int)
        ):
            commit_count = commits["totalCount"]

    nodes, reported_total = paginate_connection(
        gh,
        PR_REVIEWS_QUERY,
        {"owner": owner, "name": repo, "pr": int(pr)},
        ("repository", "pullRequest", "reviews"),
        what=f"PR #{pr} reviews",
        parent_what=f"PR #{pr}",
        on_page=_note_pull,
    )

    return PRReviews(
        nodes=nodes,
        title=pr_title,
        commit_count=commit_count,
        truncated=_count_disagrees(len(nodes), reported_total),
    )


def fetch_review_threads(
    gh: GhCLI, owner: str, repo: str, pr: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch and normalise every review comment on ``owner/repo#pr``.

    Returns (threads document, raw responses). The raw half is written to
    ``threads-raw.json`` so a surprising classification can be checked against
    what GitHub actually sent.
    """
    raw_threads, truncated = fetch_raw_threads(gh, owner, repo, pr)
    reviews = gh.api_paginated(f"repos/{owner}/{repo}/pulls/{int(pr)}/reviews")
    issue_comments = gh.api_paginated(f"repos/{owner}/{repo}/issues/{int(pr)}/comments")
    doc = build_threads_doc(
        owner=owner,
        repo=repo,
        pr=pr,
        raw_threads=raw_threads,
        reviews=reviews,
        issue_comments=issue_comments,
        truncated=truncated,
    )
    raw = {"review_threads": raw_threads, "reviews": reviews, "issue_comments": issue_comments}
    return doc, raw


def _thread_state(t: dict[str, Any]) -> str:
    """State label for one summary row: resolved/open, or the source for non-thread entries."""
    if not t.get("thread_id"):
        state = t.get("source", "")
    elif t.get("is_resolved"):
        state = "resolved"
    else:
        state = "open"
    if t.get("is_outdated"):
        state += ",outdated"
    return state


def _thread_loc(t: dict[str, Any]) -> str:
    """``path`` or ``path:line`` for one summary row; ``(PR)`` when there is no path."""
    loc = t.get("path") or "(PR)"
    if t.get("line") is not None:
        loc = f"{loc}:{t['line']}"
    return loc


def render_summary(doc: dict[str, Any]) -> str:
    """One line per entry: short id, author kind, state, location, opening text."""
    c = doc.get("counts") or {}
    lines = [
        f"# PR #{doc.get('pr_number')} review threads ({doc.get('repo')})",
        "",
        f"total {c.get('total', 0)} · unresolved {c.get('unresolved', 0)} · "
        f"resolved {c.get('resolved', 0)} · outdated {c.get('outdated', 0)} · "
        f"bot {c.get('bot', 0)} · human {c.get('human', 0)}"
        + (" · TRUNCATED" if doc.get("truncated") else ""),
        "",
    ]
    for t in doc.get("threads") or []:
        tid = (t.get("thread_id") or "-")[-8:]
        text = " ".join((t.get("opening_body") or "").split())[:100]
        lines.append(
            f"- `{tid}` {t.get('author_kind')} {_thread_state(t)} {_thread_loc(t)} — {text}"
        )
    return "\n".join(lines) + "\n"
