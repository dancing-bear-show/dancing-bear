"""``github threads``: fetch, reply, resolve and state for PR review threads."""

from __future__ import annotations

import argparse
import json
import sys

from core.cli_errors import ExitCode
from core.cli_output import emit_one
from core.github import (
    GhCLI,
    GhError,
    fetch_review_threads,
    fetch_thread_comments,
    forged_run_marker,
    has_run_marker,
    mark_body,
    render_summary,
    reply_to_thread,
    resolve_owner_repo,
    resolve_thread,
    viewer_login,
)
from core.github import threads as _threads_mod

from .cli_app import _gh, _read_body, _repo, _repo_option, _write_or_print, app

threads_group = app.group("threads", help="PR review threads: fetch, reply, resolve, state")


@threads_group.command("fetch", help="Fetch every review thread on a PR (all three surfaces)")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
@app.argument("--out", help="Write threads.json to this path (default: stdout)")
@app.argument("--raw", help="Write the raw response bundle to this path")
@app.argument("--summary", help="Write a Markdown summary to this path")
def cmd_threads_fetch(args: argparse.Namespace) -> int:
    gh = _gh()
    owner, name = resolve_owner_repo(gh, _repo(args))
    doc, raw = fetch_review_threads(gh, owner, name, int(args.pr))
    if args.raw:
        _write_or_print(args.raw, json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
    if args.summary:
        _write_or_print(args.summary, render_summary(doc))
    text = json.dumps(doc, indent=2, ensure_ascii=False)
    if args.out:
        _write_or_print(args.out, text + "\n")
    else:
        print(text)
    if doc.get("truncated"):
        # The document is still written so the partial result can be
        # inspected, but a count mismatch must not read as success: callers
        # resolve and triage from this file, and a missing page would
        # silently drop threads from both.
        print(
            "threads fetch: incomplete — a count GitHub reported did not match what was "
            "fetched (truncated: true); not safe to act on",
            file=sys.stderr,
        )
        return ExitCode.ERROR
    return ExitCode.SUCCESS


@threads_group.command("comments", help="List every comment in one review thread")
@app.argument("--thread", required=True, help="Review thread node id")
def cmd_threads_comments(args: argparse.Namespace) -> int:
    comments = fetch_thread_comments(_gh(), args.thread)
    emit_one(comments)
    return ExitCode.SUCCESS


def _try_resolve(gh: GhCLI, thread_id: str) -> tuple[bool, str | None]:
    """Attempt to resolve; return (ok, error_message).

    The reply flow needs to record BOTH the outcome and any error rather than
    raising, because the reply is already public and we still need to emit the
    result JSON before returning the exit code.
    """
    try:
        resolve_thread(gh, thread_id)
    except GhError as exc:
        return False, str(exc)
    return True, None


def _reply_result_exit(resolved_asked: bool, resolved: bool) -> int:
    """Same rule for both the reply-and-resolve and already-replied paths."""
    return ExitCode.ERROR if (resolved_asked and not resolved) else ExitCode.SUCCESS


def _handle_already_replied(
    gh: GhCLI,
    thread_id: str,
    resolve_asked: bool,
    forged: bool,
) -> int:
    """The marker check found the reply already landed on a prior run.

    Do not post a duplicate. When --resolve was asked, still try to resolve
    now: this is exactly the retry-after-a-run-died-between-reply-and-resolve
    case the marker exists for, and skipping the resolve here would leave that
    thread open forever.
    """
    resolved = False
    err: str | None = None
    if resolve_asked:
        resolved, err = _try_resolve(gh, thread_id)
    emit_one(
        {
            "thread_id": thread_id,
            "status": "already_replied",
            "comment_id": None,
            "url": None,
            "resolved": resolved,
            "forged_marker": forged,
            "error": err,
        }
    )
    return _reply_result_exit(resolve_asked, resolved)


def _handle_reply_failure(thread_id: str, exc: GhError) -> int:
    """A failed reply MUST NEVER trigger a resolve.

    The resolve would dismiss the reviewer's concern silently with no
    explanation. Emit the failure JSON and exit non-zero without touching the
    resolve path at all.
    """
    emit_one(
        {
            "thread_id": thread_id,
            "status": "failed",
            "comment_id": None,
            "url": None,
            "resolved": False,
            "forged_marker": False,
            "error": str(exc),
        }
    )
    return ExitCode.ERROR


@threads_group.command("reply", help="Reply into a thread; optionally resolve after verifying")
@app.argument("--thread", required=True, help="Review thread node id")
@app.argument("--body-file", required=True, dest="body_file", help="Body path (- for stdin)")
@app.argument(
    "--run-id", dest="run_id", help="Append a run marker; skip if our own reply carries it"
)
@app.argument("--resolve", action="store_true", help="Resolve after a verified reply")
def cmd_threads_reply(args: argparse.Namespace) -> int:
    """Post ``--body-file`` into ``--thread``.

    Any run marker already inside the body is stripped first, with or without
    ``--run-id``: a quoted marker posted under our account would read as our
    own prior reply and suppress one on whatever thread it names.

    ``--run-id`` re-fetches the whole chain first. A comment carrying
    ``<!-- dancing-bear-run: RUN -->`` counts as prior work only when the
    authenticated actor wrote it — the marker is plaintext and public, so
    anyone can paste it. Nothing is posted then; if --resolve was asked, we
    still resolve. A marker from anyone else is reported as ``forged_marker``.

    ``--resolve`` runs *only* after the reply verifiably landed. gh exits 0 on
    a GraphQL ``errors`` payload, so a resolve gated on gh's exit status alone
    would fire even when the reply never made it — dismissing the reviewer's
    concern silently.
    """
    gh = _gh()
    thread_id = str(args.thread)
    try:
        body = mark_body(_read_body(args.body_file), args.run_id)
    except GhError as exc:
        # An empty reply is a failed reply: same JSON shape, nothing posted.
        return _handle_reply_failure(thread_id, exc)
    forged = False

    if args.run_id:
        # Whole chain, not the latest comment: a reviewer may have replied
        # since our last run, and "is the latest ours?" misses exactly that.
        # A failed actor lookup or re-fetch is a failed reply: posting blind
        # could duplicate, and an unknown actor would match nothing.
        try:
            actor = viewer_login(gh)
            existing = fetch_thread_comments(gh, thread_id)
        except GhError as exc:
            return _handle_reply_failure(thread_id, exc)
        forged = forged_run_marker(existing, args.run_id, actor=actor)
        if has_run_marker(existing, args.run_id, actor=actor):
            return _handle_already_replied(gh, thread_id, bool(args.resolve), forged)

    try:
        reply = reply_to_thread(gh, thread_id, body)
    except GhError as exc:
        return _handle_reply_failure(thread_id, exc)

    resolved, resolve_error = (False, None)
    if args.resolve:
        resolved, resolve_error = _try_resolve(gh, thread_id)

    emit_one(
        {
            "thread_id": thread_id,
            "status": "replied",
            "comment_id": reply["comment_id"],
            "url": reply.get("url") or "",
            "resolved": resolved,
            "forged_marker": forged,
            "error": resolve_error,
        }
    )
    return _reply_result_exit(bool(args.resolve), resolved)


@threads_group.command("resolve", help="Resolve a thread (no reply)")
@app.argument("--thread", required=True, help="Review thread node id")
def cmd_threads_resolve(args: argparse.Namespace) -> int:
    resolve_thread(_gh(), args.thread)
    emit_one({"thread_id": args.thread, "resolved": True})
    return ExitCode.SUCCESS


@threads_group.command("state", help="Re-fetch resolution state for every thread on a PR")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
def cmd_threads_state(args: argparse.Namespace) -> int:
    gh = _gh()
    owner, name = resolve_owner_repo(gh, _repo(args))
    # A lightweight id/isResolved-only query: this verification step doesn't
    # need comment bodies, and fetch_raw_threads pages every thread's comments
    # (up to 50 inline, more via follow-up queries), which turns a large PR's
    # post-mutation check into an unnecessary N+1-style crawl.
    raw_threads, truncated = _threads_mod.fetch_thread_states(gh, owner, name, int(args.pr))
    if truncated:
        # A count GitHub reported did not match what came back, so any number
        # here is unverified. Report null, never a partial count that would
        # make an incomplete run look complete.
        emit_one(
            {
                "total": None,
                "unresolved": None,
                "unresolved_ids": None,
                "truncated": True,
                "error": "fetched thread counts did not match GitHub's reported totals",
            }
        )
        return ExitCode.ERROR
    unresolved_ids = [str(n["id"]) for n in raw_threads if not n.get("isResolved") and n.get("id")]
    emit_one(
        {
            "total": len(raw_threads),
            "unresolved": len(unresolved_ids),
            "unresolved_ids": unresolved_ids,
            "truncated": False,
        }
    )
    return ExitCode.SUCCESS


# ---- pr group ---------------------------------------------------------------
