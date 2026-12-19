"""Concern-sweep and review-round subcommand handlers for the workflow CLI.

Handles select-concerns, review-rounds, count-sweep, count-blocking and
sweep-record command handlers, plus their private helpers.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.cli_errors import ExitCode


def _gather_paths(args: argparse.Namespace) -> tuple[list[str], int | None]:
    """Collect paths from ``--paths`` and ``--paths-file``.

    ``--paths-file -`` reads stdin, so a caller can pipe
    ``git diff --name-only`` straight in instead of sharing a fixed temp file
    that concurrent agents would overwrite.

    Returns ``(paths, None)`` on success or ``([], rc)`` on error, having
    already written the error message to stderr.
    """
    paths: list[str] = list(args.paths or [])
    if not args.paths_file:
        return paths, None
    try:
        if args.paths_file == "-":
            text = sys.stdin.read()
        else:
            pf = Path(args.paths_file)
            if not pf.is_file():
                print(f"select-concerns: paths-file not found: {pf}", file=sys.stderr)
                return [], 1
            text = pf.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"select-concerns: paths-file unreadable: {exc}", file=sys.stderr)
        return [], 1
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            paths.append(stripped)
    return paths, None


def _cmd_select_concerns(args: argparse.Namespace) -> int:
    """Select concern guides for a set of file paths and an optional task_type.

    Reads paths from ``--paths`` and/or ``--paths-file``. Outputs the selected
    guides in ``--format text`` (one per line, default) or ``--format json``::

        {"guides": [...], "matched": {guide: [reasons]}}

    Exit codes: 0 success, 1 on I/O or parse error (including a missing
    concerns/selection.yaml outside a checkout), 2 on an unknown
    ``--task-type`` (the message lists the valid types from selection.yaml).
    """
    from workflow.concern_select import UnknownTaskTypeError, select_guides_with_reasons

    paths, err_rc = _gather_paths(args)
    if err_rc is not None:
        return err_rc

    task_type: str | None = args.task_type or None

    try:
        matched = select_guides_with_reasons(paths=paths, task_type=task_type)
    except UnknownTaskTypeError as exc:
        print(f"select-concerns: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # nosec B110 - surface parse errors to the caller
        print(f"select-concerns: {exc}", file=sys.stderr)
        return 1

    guides = list(matched.keys())

    if args.format == "json":
        print(json.dumps({"guides": guides, "matched": matched}, indent=2))
    else:
        for guide in guides:
            print(guide)
    return 0


def _parse_pr_list(raw: str) -> list[int]:
    """Parse a comma-separated PR list; dedupe, keeping first-seen order.

    Raises ValueError naming the bad token, or when no number is given.
    """
    numbers: list[int] = []
    for token in (t.strip() for t in raw.split(",")):
        if not token:
            continue
        if not token.isdigit() or int(token) < 1:
            raise ValueError(f"invalid --prs value {token!r}: expected positive PR numbers")
        numbers.append(int(token))
    if not numbers:
        raise ValueError("--prs names no PR numbers")
    return list(dict.fromkeys(numbers))


def _review_rounds_arg_error(args: argparse.Namespace) -> str | None:
    """Return the usage error for review-rounds' selector flags, or None."""
    from workflow.review_rounds import RECENT_MAX

    if (args.prs is None) == (args.recent is None):
        return "give exactly one of --prs or --recent"
    if args.recent is not None and not 1 <= args.recent <= RECENT_MAX:
        return f"--recent must be 1..{RECENT_MAX}, got {args.recent}"
    if args.min_threads is not None and args.min_threads < 0:
        return f"--min-threads must be >= 0, got {args.min_threads}"
    return None


def _cmd_review_rounds(args: argparse.Namespace) -> int:
    """Fetch PR review-round data and write per-PR JSON + summary.

    Accepts exactly one of --prs (explicit list) or --recent (the N most
    recent PRs, any state). --min-threads defaults to DEFAULT_MIN_THREADS for
    --recent and to 0 for --prs: a named PR is never filtered out unless the
    caller asks. Exit 1 on bad arguments, API failure or truncated pagination.
    """
    from core.gh_cli import GhError
    from core.github import client
    from core.github.repo import resolve_owner_repo
    from workflow.review_rounds import DEFAULT_MIN_THREADS, fetch_recent_prs, run_review_rounds

    error = _review_rounds_arg_error(args)
    if error:
        print(f"review-rounds: {error}", file=sys.stderr)
        return 1
    if args.prs is not None:
        try:
            pr_numbers = _parse_pr_list(args.prs)
        except ValueError as exc:
            print(f"review-rounds: {exc}", file=sys.stderr)
            return 1
    default_floor = 0 if args.prs is not None else DEFAULT_MIN_THREADS
    min_threads: int = default_floor if args.min_threads is None else args.min_threads

    gh = client()
    if args.prs is None:
        try:
            owner, repo = resolve_owner_repo(gh)
            pr_numbers = fetch_recent_prs(gh, owner, repo, args.recent)
        except GhError as exc:
            print(f"review-rounds: {exc}", file=sys.stderr)
            return 1

    if not pr_numbers:
        print("review-rounds: no PRs to process", file=sys.stderr)
        return 1

    return run_review_rounds(
        pr_numbers=pr_numbers,
        out_dir=Path(args.out_dir),
        min_threads=min_threads,
        gh=gh,
    )


def _cmd_count_sweep(args: argparse.Namespace) -> int:
    """Count a sweep pattern's matching lines under repo-relative paths.

    The pattern is reviewer-derived text; it is compiled with ``re`` and never
    reaches a shell. Exit 2 on an invalid pattern, a refused/missing path, or a
    ``--root`` outside this checkout; 1 when the scan hit its work bound (the
    count would be partial); else 0.
    """
    from workflow.sweep_count import SweepError, cli_root, count_sweep

    try:
        result = count_sweep(args.pattern, list(args.paths), root=cli_root(args.root))
    except SweepError as exc:
        print(f"count-sweep: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    print(json.dumps(result.as_dict()))
    if result.truncated:
        print(f"count-sweep: {result.reason}; the count is partial", file=sys.stderr)
        return int(ExitCode.ERROR)
    return 0


def _cmd_count_blocking(args: argparse.Namespace) -> int:
    """Derive the blocking count from a sweep-findings.json file.

    Prints the derived count to stdout. Writes a ``summary_mismatch``
    diagnostic to stderr when the agent-written "blocking" summary field
    disagrees with the derived count (the derived count is authoritative).
    Exit 2 on malformed input (not-a-list findings, non-int blocking, or
    unreadable file); else 0.
    """
    from workflow.count_blocking import cmd_count_blocking

    return cmd_count_blocking(args.findings)


def _cmd_sweep_record_write(args: argparse.Namespace) -> int:
    """Record that the concern swarm ran on HEAD. Exit 0 written, 2 refused."""
    from workflow.sweep_record import SweepRecordError, write_swept

    try:
        path, _ = write_swept(Path.cwd(), args.head, Path(args.workspace))
    except SweepRecordError as exc:
        print(f"sweep-record write: refused: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    print(path)
    return 0


def _cmd_sweep_record_waive(args: argparse.Namespace) -> int:
    """Record a waived sweep with a reason. Exit 0 written, 2 refused."""
    from workflow.sweep_record import SweepRecordError, write_waived

    try:
        path, _ = write_waived(Path.cwd(), args.head, args.reason)
    except SweepRecordError as exc:
        print(f"sweep-record waive: refused: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    print(path)
    return 0


def _cmd_sweep_record_check(args: argparse.Namespace) -> int:
    """Print the record's mode. Exit 0 found, 1 none, 2 malformed sha."""
    from workflow.sweep_record import SweepRecordError, read_record, validate_sha

    try:
        validate_sha(args.head)
        record = read_record(Path.cwd(), args.head)
    except SweepRecordError as exc:
        print(f"sweep-record check: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    if record is None:
        print(f"sweep-record check: no record for {args.head}", file=sys.stderr)
        return int(ExitCode.ERROR)
    print(record.mode)
    return 0
