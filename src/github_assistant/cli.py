"""GitHub CLI over ``core.github``.

Handlers are thin: parse args, read body files, call ``core.github``, print
JSON. The interesting invariants (pagination, response verification, run-marker
idempotency) live in ``core.github`` and are tested there; this module tests
the wiring (argv shape, exit codes, body-file routing).

Every subcommand shares:

* ``--repo OWNER/NAME`` — defaults to the current checkout, resolved with
  ``gh repo view`` inside ``core.github.repo.resolve_owner_repo``. The
  exceptions are ``threads comments|reply|resolve``: they address a thread by
  its GraphQL node id, which is global, so they take no ``--repo`` rather than
  accept one they would ignore;
* ``client()`` from ``core.github`` — scrubs ``GITHUB_TOKEN`` so a stale export
  cannot silently override gh's keyring credentials.

Bodies (replies, PR bodies, comments) are always taken from a file path
(``--body-file PATH``, ``-`` for stdin), never from an argv string. That is the
whole point of the CLI: review-derived text never passes through a shell.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from core.assistant import BaseAssistant
from core.cli_errors import CLIError, ExitCode
from core.cli_framework import CLIApp
from core.cli_framework_types import CommandFunc
from core.cli_output import emit_one
from core.github import (
    GhCLI,
    GhError,
    client,
    fetch_review_threads,
    fetch_thread_comments,
    forged_run_marker,
    has_run_marker,
    mark_body,
    mark_reply_to,
    render_summary,
    reply_to_thread,
    resolve_owner_repo,
    resolve_thread,
    viewer_login,
)
from core.github import activity as _activity
from core.github import copilot as _copilot
from core.github import pulls as _pulls
from core.github import review_cycle as _review_cycle
from core.github import summary as _summary
from core.github import threads as _threads_mod

from .meta import META

assistant = BaseAssistant(META.app_id, META.agentic_fallback)

app = CLIApp(
    "github",
    "GitHub porcelain over core.github",
    add_common_args=False,  # own flag set; --output would collide with --out
)


@lru_cache(maxsize=1)
def _lazy_agentic():
    from . import agentic as _agentic

    return _agentic.emit_agentic_context


# ---- helpers ----------------------------------------------------------------


def _read_body(path: str, *, option: str = "--body-file") -> str:
    """Read a body (or title) file. ``-`` means stdin.

    The whole point of ``--body-file`` is that review-derived text never
    reaches an argv, so this helper deliberately reads the *literal* file
    content: no shell expansion, no stripping of a leading ``@``, no
    interpretation whatsoever. ``option`` names the flag in the error, so a
    bad --title-file is reported as --title-file.
    """
    if path == "-":
        return sys.stdin.read()
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CLIError(f"cannot read {option} {path}: {exc}", ExitCode.USAGE) from exc


def _write_or_print(path: str | None, text: str) -> None:
    """Write to a caller-named path (creating parent dirs) or stdout."""
    if not path:
        print(text, end="" if text.endswith("\n") else "\n")
        return
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


def _gh() -> GhCLI:
    """Every subcommand uses the token-scrubbed client."""
    return client()


def _repo_option() -> Callable[[CommandFunc], CommandFunc]:
    """The ``--repo`` argument shared by every repo-scoped subcommand."""
    return app.argument("--repo", help="OWNER/NAME (defaults to current checkout)")


def _repo(args: argparse.Namespace) -> str | None:
    """Common ``--repo`` argument, threaded through unchanged."""
    return getattr(args, "repo", None) or None


# ---- top-level: repo --------------------------------------------------------


@app.command("repo", help="Print owner/name for --repo or the current checkout")
@_repo_option()
@app.argument("--format", choices=("text", "json"), default="text", help="Output format")
def cmd_repo(args: argparse.Namespace) -> int:
    owner, name = resolve_owner_repo(_gh(), _repo(args))
    if args.format == "json":
        emit_one({"owner": owner, "name": name, "nameWithOwner": f"{owner}/{name}"})
    else:
        print(f"{owner}/{name}")
    return ExitCode.SUCCESS


# ---- threads group ----------------------------------------------------------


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


pr_group = app.group("pr", help="Pull request porcelain: view, diff, create, edit, checks, list")


def _pr_arg(args: argparse.Namespace) -> int | None:
    """``--pr`` is optional across the group: None means "current branch's PR"."""
    pr = getattr(args, "pr", None)
    return int(pr) if pr is not None else None


@pr_group.command("view", help="Read PR fields; --value prints one bare scalar for $(...)")
@_repo_option()
@app.argument("--pr", type=int, help="PR number (default: current branch's PR)")
@app.argument("--fields", help="Comma-separated JSON fields to return")
@app.argument("--value", help="Return this ONE field as a bare scalar")
def cmd_pr_view(args: argparse.Namespace) -> int:
    if not args.fields and not args.value:
        raise CLIError("pr view needs --fields or --value", ExitCode.USAGE)
    if args.fields and args.value:
        raise CLIError("--fields and --value are mutually exclusive", ExitCode.USAGE)
    gh = _gh()
    if args.value:
        data = _pulls.pr_view(gh, _pr_arg(args), [args.value], repo=_repo(args))
        value = data.get(args.value)
        # Strings and numbers print bare so `$(./bin/github pr view --value X)`
        # yields a usable scalar. Non-scalars (object, list) print as compact
        # JSON on one line -- a workflow that then pipes into `jq .login` needs
        # a valid JSON literal, and Python's repr of a dict is not one.
        # Booleans go through json.dumps too: print(True) emits `True`, which
        # neither JSON nor a shell `[ "$x" = true ]` test recognises.
        if value is None:
            print("")
        elif isinstance(value, str):
            print(value)
        else:
            print(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
        return ExitCode.SUCCESS
    fields = [f.strip() for f in args.fields.split(",") if f.strip()]
    emit_one(_pulls.pr_view(gh, _pr_arg(args), fields, repo=_repo(args)))
    return ExitCode.SUCCESS


@pr_group.command("diff", help="Print the PR's unified diff, or its changed paths")
@_repo_option()
@app.argument("--pr", type=int, help="PR number (default: current branch's PR)")
@app.argument(
    "--name-only", action="store_true", dest="name_only", help="One changed path per line"
)
def cmd_pr_diff(args: argparse.Namespace) -> int:
    if args.name_only:
        # pr_files strips blank lines and returns a clean list, which is what
        # callers piping into xargs actually want; a raw diff --name-only can
        # emit a trailing empty line under some gh versions.
        for path in _pulls.pr_files(_gh(), _pr_arg(args), repo=_repo(args)):
            print(path)
        return ExitCode.SUCCESS
    text = _pulls.pr_diff(_gh(), _pr_arg(args), repo=_repo(args))
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    return ExitCode.SUCCESS


def _strip_one_line_ending(text: str) -> str:
    """Drop a single trailing ``\\r\\n``, ``\\n`` or ``\\r`` — never more.

    ``rstrip`` would also swallow blank lines, so ``title\\n\\n`` would pass
    the one-line check it should fail.
    """
    for ending in ("\r\n", "\n", "\r"):
        if text.endswith(ending):
            return text[: -len(ending)]
    return text


def _required_title(args: argparse.Namespace) -> str:
    """The PR title for ``pr create``, which cannot proceed without one."""
    title = _title(args, required=True)
    if title is None:  # _title already raised; this narrows the type
        raise CLIError("pr create needs --title or --title-file", ExitCode.USAGE)
    return title


def _title(args: argparse.Namespace, *, required: bool) -> str | None:
    """The PR title from --title or --title-file (exactly one when required).

    --title-file exists so a title composed from PR or reviewer text never has
    to be written into a shell command: the caller writes it to a file with a
    non-shell tool and passes the path. A trailing newline is dropped; an
    embedded one is refused, since GitHub titles are a single line.
    """
    inline, path = getattr(args, "title", None), getattr(args, "title_file", None)
    if inline is not None and path is not None:
        raise CLIError("pass --title or --title-file, not both", ExitCode.USAGE)
    if path is None:
        if required and inline is None:
            raise CLIError("pr create needs --title or --title-file", ExitCode.USAGE)
        return inline
    if path == "-" and getattr(args, "body_file", None) == "-":
        # One stdin cannot carry two values: the title read would consume it
        # and the body would read EOF — for pr edit, silently emptying the
        # PR body. Refuse before reading anything.
        raise CLIError("--title-file and --body-file cannot both be - (stdin)", ExitCode.USAGE)
    title = _strip_one_line_ending(_read_body(path, option="--title-file"))
    if not title.strip():
        raise CLIError(f"--title-file {path} is empty", ExitCode.USAGE)
    if "\n" in title or "\r" in title:
        raise CLIError(f"--title-file {path} holds more than one line", ExitCode.USAGE)
    return title


@pr_group.command("create", help="Open a PR from a body file; return {number,url}")
@_repo_option()
@app.argument("--base", required=True, help="Base branch")
@app.argument("--title", help="PR title (or --title-file)")
@app.argument("--title-file", dest="title_file", help="Title path, one line (- for stdin)")
@app.argument("--body-file", required=True, dest="body_file", help="Body path (- for stdin)")
@app.argument("--head", help="Head branch (default: current)")
@app.argument("--draft", action="store_true", help="Open as draft")
def cmd_pr_create(args: argparse.Namespace) -> int:
    title = _required_title(args)
    body = _read_body(args.body_file)
    data = _pulls.pr_create(
        _gh(),
        base=args.base,
        title=title,
        body=body,
        head=args.head,
        draft=bool(args.draft),
        repo=_repo(args),
    )
    emit_one({"number": data.get("number"), "url": data.get("url")})
    return ExitCode.SUCCESS


@pr_group.command("edit", help="Edit PR title/body; exit 1 if GitHub does not hold what was sent")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
@app.argument("--title", help="New title (or --title-file)")
@app.argument("--title-file", dest="title_file", help="Title path, one line (- for stdin)")
@app.argument("--body-file", dest="body_file", help="Body path (- for stdin)")
def cmd_pr_edit(args: argparse.Namespace) -> int:
    title = _title(args, required=False)
    if title is None and args.body_file is None:
        raise CLIError("pr edit needs --title, --title-file or --body-file", ExitCode.USAGE)
    body = _read_body(args.body_file) if args.body_file else None
    got = _pulls.pr_edit(
        _gh(),
        int(args.pr),
        title=title,
        body=body,
        repo=_repo(args),
    )
    emit_one(got)
    return ExitCode.SUCCESS


@pr_group.command("ready", help="Mark a draft PR ready for review")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
def cmd_pr_ready(args: argparse.Namespace) -> int:
    _pulls.pr_ready(_gh(), int(args.pr), repo=_repo(args))
    return ExitCode.SUCCESS


@pr_group.command("checks", help="List PR checks; --watch blocks until they finish")
@_repo_option()
@app.argument("--pr", type=int, help="PR number (default: current branch's PR)")
@app.argument("--watch", action="store_true", help="Block until checks finish; exit code is gh's")
@app.argument("--interval", type=int, default=60, help="--watch poll interval (seconds)")
def cmd_pr_checks(args: argparse.Namespace) -> int:
    if args.watch:
        # Watch mode surfaces gh's own exit code (0 = all passed). Same
        # bucket-vs-exit-code trap as unwatched checks: gh exits nonzero while
        # pending, so the caller must interpret the code — never a stdout body.
        return _pulls.pr_checks_watch(
            _gh(), _pr_arg(args), interval=int(args.interval), repo=_repo(args)
        )
    emit_one(_pulls.pr_checks(_gh(), _pr_arg(args), repo=_repo(args)))
    return ExitCode.SUCCESS


@pr_group.command("list", help="List PRs matching filters as JSON rows")
@_repo_option()
@app.argument("--state", choices=("open", "closed", "merged", "all"), default="open")
@app.argument("--limit", type=int, default=30)
@app.argument("--author", help="Filter by author login")
@app.argument("--head", help="Filter by head branch")
@app.argument("--search", help="gh search expression")
@app.argument("--fields", required=True, help="Comma-separated JSON fields to return")
def cmd_pr_list(args: argparse.Namespace) -> int:
    fields = [f.strip() for f in args.fields.split(",") if f.strip()]
    if not fields:
        raise CLIError("--fields must name at least one field", ExitCode.USAGE)
    rows = _pulls.pr_list(
        _gh(),
        fields=fields,
        state=args.state,
        limit=int(args.limit),
        author=args.author,
        head=args.head,
        search=args.search,
        repo=_repo(args),
    )
    emit_one(rows)
    return ExitCode.SUCCESS


@pr_group.command("comment", help="Post a PR-level comment from a body file; print its URL")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
@app.argument("--body-file", required=True, dest="body_file", help="Body path (- for stdin)")
@app.argument(
    "--run-id",
    dest="run_id",
    help="Post at most once per run (marker + actor check); print a JSON status",
)
@app.argument(
    "--in-reply-to",
    dest="in_reply_to",
    type=int,
    help="Issue comment id this answers; adds a marker later runs read as answered",
)
def cmd_pr_comment(args: argparse.Namespace) -> int:
    gh = _gh()
    body = _read_body(args.body_file)
    if args.in_reply_to is not None:
        body = mark_reply_to(body, args.in_reply_to)
    if not args.run_id:
        print(_pulls.pr_comment(gh, int(args.pr), body, repo=_repo(args)))
        return ExitCode.SUCCESS
    try:
        owner, name = resolve_owner_repo(gh, _repo(args))
        record = _pulls.pr_comment_once(gh, owner, name, int(args.pr), body, run_id=args.run_id)
    except GhError as exc:
        emit_one({"status": "failed", "url": None, "forged_marker": False, "error": str(exc)})
        return ExitCode.ERROR
    emit_one({**record, "error": None})
    return ExitCode.SUCCESS


@pr_group.command("comments", help="List every review or issue comment on a PR")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
@app.argument(
    "--kind",
    choices=("review", "issue"),
    default="review",
    help="review = inline pulls/N/comments; issue = issues/N/comments",
)
def cmd_pr_comments(args: argparse.Namespace) -> int:
    gh = _gh()
    owner, name = resolve_owner_repo(gh, _repo(args))
    emit_one(_pulls.pr_comments(gh, owner, name, int(args.pr), kind=args.kind))
    return ExitCode.SUCCESS


@pr_group.command("review-comment", help="Post an inline review comment anchored to path:line")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
@app.argument("--path", required=True, help="File path in the PR diff")
@app.argument("--line", required=True, type=int, help="Line in the file (RIGHT side = new code)")
@app.argument("--side", choices=("RIGHT", "LEFT"), default="RIGHT", help="Diff side")
@app.argument(
    "--commit", dest="commit_id", help="Commit SHA (default: the PR head SHA from GitHub)"
)
@app.argument("--body-file", required=True, dest="body_file", help="Body path (- for stdin)")
def cmd_pr_review_comment(args: argparse.Namespace) -> int:
    gh = _gh()
    owner, name = resolve_owner_repo(gh, _repo(args))
    emit_one(
        _pulls.pr_review_comment(
            gh,
            owner,
            name,
            int(args.pr),
            path=args.path,
            line=int(args.line),
            side=args.side,
            commit_id=args.commit_id,
            body=_read_body(args.body_file),
        )
    )
    return ExitCode.SUCCESS


def _summary_targets(gh: GhCLI, args: argparse.Namespace) -> list[int]:
    """``--pr`` alone, or the numbers ``pr list`` returns for the filters."""
    if args.pr is not None:
        return [int(args.pr)]
    rows = _pulls.pr_list(
        gh,
        fields=["number"],
        state=args.state,
        limit=int(args.limit),
        author=args.author,
        repo=_repo(args),
    )
    return [int(r["number"]) for r in rows if isinstance(r, dict) and r.get("number") is not None]


@pr_group.command("summary", help="Summarize PRs: size, branches, top dirs; path-filterable")
@_repo_option()
@app.argument("--pr", type=int, help="One PR (else list by --state/--author/--limit)")
@app.argument("--state", choices=("open", "closed", "merged", "all"), default="merged")
@app.argument("--author", help="Filter by author login (@me allowed)")
@app.argument("--limit", type=int, default=5, help="Max PRs scanned before path filtering")
@app.argument(
    "--include-path",
    action="append",
    default=[],
    dest="include_path",
    help="Keep PRs touching this path (repeatable)",
)
@app.argument(
    "--exclude-path",
    action="append",
    default=[],
    dest="exclude_path",
    help="Drop PRs touching this path (repeatable)",
)
@app.argument("--path-mode", choices=_summary.PATH_MODES, default="prefix", dest="path_mode")
@app.argument("--files", action="store_true", help="Include per-file changes in JSON")
@app.argument("--format", choices=("json", "text"), default="json", help="Output format")
def cmd_pr_summary(args: argparse.Namespace) -> int:
    gh = _gh()
    owner, name = resolve_owner_repo(gh, _repo(args))
    summaries = []
    for number in _summary_targets(gh, args):
        s = _summary.fetch_pr_summary(gh, owner, name, number)
        if _summary.matches_paths(
            (f.path for f in s.files),
            include=args.include_path,
            exclude=args.exclude_path,
            mode=args.path_mode,
        ):
            summaries.append(s)
    if args.format == "text":
        text = "\n".join(_summary.render_summary_text(s) for s in summaries)
        print(text or "No matching pull requests.")
        return ExitCode.SUCCESS
    rows = [s.to_dict() for s in summaries]
    if not args.files:
        for row in rows:
            row.pop("files", None)
    emit_one(rows)
    return ExitCode.SUCCESS


# ---- activity ---------------------------------------------------------------


@app.command("activity", help="My recent PRs, open review requests, and issues")
@app.argument("--owner", help="Limit to repos owned by this user/org")
@app.argument("--limit", type=int, default=10, help="Max items per section (1-100)")
@app.argument("--format", choices=("json", "text"), default="json", help="Output format")
def cmd_activity(args: argparse.Namespace) -> int:
    data = _activity.fetch_activity(_gh(), owner=args.owner, limit=int(args.limit))
    if args.format == "text":
        sys.stdout.write(_activity.render_activity_text(data))
    else:
        emit_one(data.to_dict())
    return ExitCode.SUCCESS


# ---- copilot group ----------------------------------------------------------


copilot_group = app.group("copilot", help="Copilot reviewer: re-request, full review round-trip")


@copilot_group.command("request", help="Request a Copilot (re-)review on a PR")
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
@app.argument("--dry-run", action="store_true", dest="dry_run", help="Report only; request nothing")
def cmd_copilot_request(args: argparse.Namespace) -> int:
    gh = _gh()
    owner, name = resolve_owner_repo(gh, _repo(args))
    switch = _copilot.copilot_review_switch()
    if switch.warning:
        print(f"warning: {switch.warning}", file=sys.stderr)
    out: dict[str, Any] = {
        "pr": int(args.pr),
        "requested": False,
        "planned": False,
        "skip_reason": None,
        "requested_reviewers": [],
    }
    if not switch.enabled:
        out["skip_reason"] = _review_cycle.SKIP_DISABLED
    elif args.dry_run:
        out["planned"] = True
    else:
        out["requested_reviewers"] = _copilot.request_copilot_review(gh, owner, name, int(args.pr))
        out["requested"] = True
    emit_one(out)
    return ExitCode.SUCCESS


@copilot_group.command(
    "cycle", help="Reply to + resolve open Copilot threads, then re-request review"
)
@_repo_option()
@app.argument("--pr", required=True, type=int, help="PR number")
@app.argument("--body-file", required=True, dest="body_file", help="Reply body path (- for stdin)")
@app.argument("--run-id", dest="run_id", help="Append a run marker; skip threads already answered")
@app.argument(
    "--no-request", action="store_true", dest="no_request", help="Skip the re-review request"
)
@app.argument("--dry-run", action="store_true", dest="dry_run", help="Report only; post nothing")
def cmd_copilot_cycle(args: argparse.Namespace) -> int:
    gh = _gh()
    owner, name = resolve_owner_repo(gh, _repo(args))
    opts = _review_cycle.CycleOptions(
        body=_read_body(args.body_file),
        run_id=args.run_id,
        request=not args.no_request,
        dry_run=bool(args.dry_run),
    )
    result = _review_cycle.run_review_cycle(gh, owner, name, int(args.pr), opts)
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    emit_one(result.to_dict())
    return ExitCode.ERROR if result.errors else ExitCode.SUCCESS


# ---- run group --------------------------------------------------------------


run_group = app.group("run", help="Workflow run helpers")


@run_group.command("log", help="Print a workflow run's failed-step log (or --all)")
@_repo_option()
@app.argument("--run", required=True, help="Workflow run id")
@app.argument("--all", action="store_true", dest="all_steps", help="Print the whole log")
def cmd_run_log(args: argparse.Namespace) -> int:
    text = _pulls.run_log(_gh(), args.run, failed_only=not args.all_steps, repo=_repo(args))
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    return ExitCode.SUCCESS


# ---- entry point ------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Entry point for the GitHub CLI."""
    return app.run_with_assistant(
        assistant,
        emit_func=lambda fmt, compact: _lazy_agentic()(fmt, compact),
        argv=argv,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
