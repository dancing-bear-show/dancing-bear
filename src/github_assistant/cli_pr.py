"""``github pr`` porcelain plus ``github activity``."""

from __future__ import annotations

import argparse
import json
import sys

from core.cli_errors import CLIError, ExitCode
from core.cli_output import emit_one
from core.github import (
    GhCLI,
    GhError,
    mark_reply_to,
    resolve_owner_repo,
)
from core.github import activity as _activity
from core.github import pulls as _pulls
from core.github import summary as _summary

from .cli_app import _gh, _read_body, _repo, _repo_option, app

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
