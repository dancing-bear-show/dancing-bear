"""Tested GitHub access: review threads, replies, resolution, repo identity.

The single implementation behind ``./bin/github``, ``bin/pr-assistant``, and the
workflow stages that used to re-specify these calls as prose. Everything goes
through ``core.gh_cli.GhCLI``; construct it with ``client()`` so a stale
``GITHUB_TOKEN`` cannot silently override gh's own credentials.
"""

from __future__ import annotations

from core.gh_cli import GhCLI, GhError

from .authors import classify_author, is_copilot_reviewer, normalize_login
from .mutations import (
    forged_run_marker,
    has_run_marker,
    mark_body,
    mark_reply_to,
    reply_and_resolve,
    reply_to_marker,
    reply_to_thread,
    resolve_thread,
    run_marker,
    strip_run_markers,
    viewer_login,
)
from .repo import resolve_owner_repo
from .threads import (
    PRReviews,
    build_threads_doc,
    fetch_pr_reviews,
    fetch_raw_threads,
    fetch_review_threads,
    fetch_thread_comments,
    fetch_thread_states,
    render_summary,
)

__all__ = [
    "GhCLI",
    "GhError",
    "PRReviews",
    "build_threads_doc",
    "classify_author",
    "client",
    "fetch_pr_reviews",
    "fetch_raw_threads",
    "fetch_review_threads",
    "fetch_thread_comments",
    "fetch_thread_states",
    "forged_run_marker",
    "has_run_marker",
    "is_copilot_reviewer",
    "mark_body",
    "mark_reply_to",
    "reply_to_marker",
    "normalize_login",
    "render_summary",
    "reply_and_resolve",
    "reply_to_thread",
    "resolve_owner_repo",
    "resolve_thread",
    "run_marker",
    "strip_run_markers",
    "viewer_login",
]


#: Upper bound for one gh call, in seconds. Generous because a paginated
#: fetch of a busy PR is several round trips inside a single process.
GH_TIMEOUT_SECONDS = 300


def client() -> GhCLI:
    """A GhCLI that ignores an exported ``GITHUB_TOKEN`` and never hangs.

    Every call is bounded by ``GH_TIMEOUT_SECONDS``; ``pr checks --watch`` is
    the one call that opts out, because blocking is its job.
    """
    return GhCLI(scrub_github_token=True, timeout=GH_TIMEOUT_SECONDS)
