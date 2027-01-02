"""PR-review-thread subcommand handlers for the workflow CLI.

Handles check-fix-index, thread-fingerprints, check-thread-ids,
aggregate-fix-results, parse-overview and merge-fix-results command
handlers, plus their private helpers. The checkout-gate handlers live in
cli_dispatch_gate; the concern/sweep/review-round handlers in
cli_dispatch_sweep.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.cli_errors import CLIError, ExitCode
from core.cli_output import emit_one


def _require_object_list(path: Path, data: dict, key: str) -> None:
    """Raise unless ``data[key]`` exists and is a list of objects."""
    if key not in data:
        raise CLIError(
            f"{path} has no '{key}' key: it was produced by a fetch that "
            "does not preserve it. Re-run the pr-review-threads fragment "
            "before parsing the overview.",
            ExitCode.USAGE,
        )
    if not isinstance(data[key], list):
        raise CLIError(
            f"{path} has a malformed '{key}': expected a list, got {type(data[key]).__name__}.",
            ExitCode.USAGE,
        )
    for index, element in enumerate(data[key]):
        if not isinstance(element, dict):
            raise CLIError(
                f"{path} has a malformed '{key}[{index}]': expected an "
                f"object, got {type(element).__name__}.",
                ExitCode.USAGE,
            )


def _load_threads_json(path: Path) -> dict:
    """Read and shape-check a threads.json before any parsing.

    Every defect caught here would otherwise degrade to present:false /
    status:ok — indistinguishable from a PR that genuinely has no Copilot
    overview — so a broken input would read as a clean pass and triage would
    silently skip every overview rule.
    """
    if not path.is_file():
        raise CLIError(f"threads file not found: {path}", ExitCode.USAGE)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CLIError(f"threads file is not valid JSON: {exc}", ExitCode.USAGE) from exc
    if not isinstance(data, dict):
        raise CLIError(
            f"{path} is not a JSON object (got {type(data).__name__}).",
            ExitCode.USAGE,
        )
    for key in ("review_bodies", "threads"):
        _require_object_list(path, data, key)
    return data


def _cmd_check_fix_index(args: argparse.Namespace) -> int:
    """Fail unless every fix-index.json entry has a unique ``id`` and a unique,
    filename-safe ``file_id``, no file is owned by two items (``path`` or
    ``extra_paths``, compared symlink-resolved and case-folded), every extra
    path is shell-safe and not protected, and no path (primary or extra)
    resolves via a symlink outside the checkout or into a protected path. The
    root is this checkout, not the cwd.
    Exit 0 pass, 1 fail. Offending entries are named
    by position only -- a rejected value is untrusted text and is never echoed.
    """
    from workflow.review_ids import check_fix_index

    try:
        result = check_fix_index(args.file)
    except ValueError as exc:
        print(f"check-fix-index: {exc}", file=sys.stderr)
        return 1
    for failure in result.failures:
        print(f"check-fix-index: {failure}", file=sys.stderr)
    status = "ok" if result.ok else "FAILED"
    print(f"check-fix-index: {status} checked={result.checked} failed={len(result.failures)}")
    return 0 if result.ok else 1


def _cmd_thread_fingerprints(args: argparse.Namespace) -> int:
    """Write each threads.json entry's discriminators as a JSON list to stdout."""
    from workflow.review_ids import thread_fingerprints

    try:
        rows = thread_fingerprints(args.file)
    except ValueError as exc:
        print(f"thread-fingerprints: {exc}", file=sys.stderr)
        return 1
    emit_one(rows)
    return 0


def _cmd_check_thread_ids(args: argparse.Namespace) -> int:
    """Id-coherence gate: triage.json thread ids against threads.json.

    Exit 0 pass, 1 halt. A coordinate-only difference is a halt unless
    ``--repair`` is given, in which case triage.json is rewritten with the
    fetch's coordinates. Every other issue halts regardless, and nothing is
    written when anything halts.
    """
    from workflow.review_thread_coherence import apply_relabels, check_thread_ids

    try:
        result = check_thread_ids(args.threads, args.triage)
    except ValueError as exc:
        print(f"check-thread-ids: {exc}", file=sys.stderr)
        return 1
    halts = result.halts(repair=args.repair)
    for halt in halts:
        print(f"check-thread-ids: {halt}", file=sys.stderr)
    repaired = 0
    if not halts and result.relabels:
        apply_relabels(args.triage, result.relabels)
        repaired = len(result.relabels)
    print(
        f"check-thread-ids: {'HALT' if halts else 'ok'} checked={result.checked} "
        f"repaired={repaired} skipped_null={result.skipped_null} halted={len(halts)}"
    )
    return 1 if halts else 0


def _cmd_aggregate_fix_results(args: argparse.Namespace) -> int:
    """Merge per-finding fixer results into fix-results.json.

    Exit 0 once the aggregate is written -- missing results and key mismatches
    are recorded IN it for downstream stages, not treated as a failure here.
    Exit 1, writing nothing, if fix-index.json is unreadable or fails the
    fix-index gate. The summary names counts only.
    """
    from core.fileutil import atomic_write_json
    from workflow.review_fix_results import aggregate_fix_results

    try:
        merged = aggregate_fix_results(args.index, args.fixes_dir)
    except ValueError as exc:
        print(f"aggregate-fix-results: {exc}", file=sys.stderr)
        return 1
    doc = merged.to_json()
    atomic_write_json(args.out, doc)
    print(
        f"aggregate-fix-results: expected={doc['total_expected']} "
        f"results={doc['total_results']} missing={len(doc['missing_results'])} "
        f"failed_tests={len(doc['failed_tests'])} key_mismatches={len(doc['key_mismatches'])} "
        f"out_of_scope_requests={len(doc['out_of_scope_requests'])}"
    )
    return 0


def _tracked_files() -> list[str]:
    """Tracked paths of the current checkout; empty outside a repo.

    Only used to resolve a bare filename a reviewer cited. Empty means such a
    citation stays unresolved (path null), which is the safe direction.
    """
    from core.process import run_binary

    run = run_binary(("git", "ls-files", "-z"), cwd=Path.cwd(), timeout=30.0)
    if run.returncode != 0:
        return []
    return [p for p in run.stdout.split("\0") if p]


def _cmd_parse_overview(args: argparse.Namespace) -> int:
    """Parse Copilot overview bodies out of a fetched threads.json.

    The parser lives in core.copilot_overview so it is unit-testable; this
    handler only does I/O. Workflow stages call it rather than reimplementing
    the scan inline, which is how the documented rules and the executed ones
    stay the same thing.
    """
    from core.copilot_overview import parse_overview

    data = _load_threads_json(Path(args.threads_json))
    pr_number = args.pr_number or str(data.get("pr_number") or "")

    if args.all_claude_reviews:
        from core.claude_review import claude_finding_comments

        comments = claude_finding_comments(data["threads"], _tracked_files())
        result: dict = {"pr_number": pr_number, "comments": comments, "total": len(comments)}
    else:
        result = parse_overview(
            review_bodies=data["review_bodies"],
            threads=data["threads"],
            pr_number=pr_number,
            repo_files=_tracked_files(),
        )

    rendered = json.dumps(result, indent=2, sort_keys=True)
    if args.out_path:
        out = Path(args.out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered + "\n", encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(rendered)
    return 0


def _read_json_file(path: str, label: str) -> tuple[object, bool]:
    """``(document, True)``, or ``(None, False)`` after printing why not."""
    from workflow.json_read import JsonReadError, JsonReadFailure, read_json

    try:
        return read_json(path), True
    except JsonReadError as exc:
        problem = "is not valid JSON" if exc.kind is JsonReadFailure.INVALID else "is unreadable"
        print(f"merge-fix-results: {label} {problem}: {exc.detail}", file=sys.stderr)
        return None, False


def _cmd_merge_fix_results(args: argparse.Namespace) -> int:
    """Merge fix-results.json and refix-results.json into one file.

    Both inputs are aggregate-fix-results output (the refix one against
    refix-index.json); see :mod:`workflow.fix_merge` for the validation and
    merge rules. Exit 0 once the merged file is written. Exit 1, writing
    nothing, if an input is missing or not JSON. Exit 2, writing nothing, if
    either document has a field of the wrong shape, an unsafe or unclaimed
    files_changed path, a missing/non-string/repeated result id, or a retry
    for a finding fix-results does not know.
    """
    from core.fileutil import atomic_write_json
    from workflow.fix_merge import merge_fix_docs, parse_fix_doc

    primary, ok_primary = _read_json_file(args.fix_results, "fix-results")
    retry, ok_retry = _read_json_file(args.refix_results, "refix-results")
    if not (ok_primary and ok_retry):
        return int(ExitCode.ERROR)
    try:
        merged = merge_fix_docs(
            parse_fix_doc(primary, "fix-results"), parse_fix_doc(retry, "refix-results")
        )
    except ValueError as exc:
        print(f"merge-fix-results: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    atomic_write_json(args.out, merged)
    print(
        f"merge-fix-results: results={merged['total_results']} "
        f"files_changed={len(merged['files_changed'])} "
        f"failed_tests={len(merged['failed_tests'])} "
        f"missing={len(merged['missing_results'])}"
    )
    return 0
