"""PR-review and fix-gate subcommand registrations for the workflow CLI.

Registers validate-fragment, check-params and the review-thread/fixer
gate commands on ``cli_app.app``. Imported after cli_commands so the
registration order (and so ``--help`` order) is unchanged.
"""

from __future__ import annotations

import argparse

from workflow.cli_app import _format_kwargs, app
from workflow.cli_dispatch import _cmd_validate_fragment
from workflow.cli_dispatch_gate import _cmd_check_unlisted, _cmd_snapshot_dirty
from workflow.cli_dispatch_inspect import _cmd_check_params
from workflow.cli_dispatch_review import (
    _cmd_aggregate_fix_results,
    _cmd_check_fix_index,
    _cmd_check_thread_ids,
    _cmd_merge_fix_results,
    _cmd_thread_fingerprints,
)
from workflow.cli_dispatch_sweep import _cmd_count_blocking, _cmd_count_sweep, _cmd_review_rounds


@app.command(
    "validate-fragment",
    help="Validate a workflow fragment YAML (must have top-level 'fragment: true' key)",
)
@app.argument("file", help="Path to fragment YAML file")
@app.argument("--strict", action="store_true", help="Treat warnings as errors")
@app.argument("--format", "-f", **_format_kwargs(formats=["json", "yaml", "table"], default="yaml"))
def cmd_validate_fragment(args: argparse.Namespace) -> int:
    return _cmd_validate_fragment(args)


@app.command(
    "check-params",
    help="Validate params read from a workspace JSON file (exit 0 pass, 1 fail)",
)
@app.argument("file", help="Path to manifest.json (or another engine/stage JSON file)")
@app.argument(
    "--check",
    action="append",
    default=[],
    required=True,
    metavar="name=regex",
    help="Param name and full-match regex it must satisfy (repeatable)",
)
@app.argument(
    "--top-level",
    action="store_true",
    help="Read params from the document root instead of its 'trigger_params' key",
)
@app.argument(
    "--print",
    dest="print_param",
    default=None,
    metavar="name",
    help="Also write this param's value to stdout, only if every --check passed "
    "(the name must be one of them)",
)
def cmd_check_params(args: argparse.Namespace) -> int:
    return _cmd_check_params(args)


@app.command(
    "check-fix-index",
    help="Fail unless every fix-index.json id is unique and every file_id unique and filename-safe",
)
@app.argument("file", help="Path to fix-index.json")
def cmd_check_fix_index(args: argparse.Namespace) -> int:
    return _cmd_check_fix_index(args)


@app.command(
    "thread-fingerprints",
    help="Print each threads.json entry's database_id and body fingerprint as JSON",
)
@app.argument("file", help="Path to threads.json")
def cmd_thread_fingerprints(args: argparse.Namespace) -> int:
    return _cmd_thread_fingerprints(args)


@app.command(
    "check-thread-ids",
    help="Id-coherence gate: triage.json thread ids vs threads.json (exit 0 pass, 1 halt)",
)
@app.argument("threads", help="Path to threads.json (the fetch)")
@app.argument("triage", help="Path to triage.json")
@app.argument(
    "--repair",
    action="store_true",
    help="Rewrite triage.json with the fetch's coordinates when only coordinates differ",
)
def cmd_check_thread_ids(args: argparse.Namespace) -> int:
    return _cmd_check_thread_ids(args)


@app.command(
    "aggregate-fix-results",
    help="Merge fixes/<file_id>.json into fix-results.json, verifying each result's identity",
)
@app.argument("index", help="Path to fix-index.json")
@app.argument("fixes_dir", help="Directory holding <file_id>.json result files")
@app.argument("out", help="Path to write fix-results.json")
def cmd_aggregate_fix_results(args: argparse.Namespace) -> int:
    return _cmd_aggregate_fix_results(args)


@app.command(
    "snapshot-dirty",
    help="Record the checkout's dirty/untracked paths and content hashes as JSON",
)
@app.argument("out", help="Path to write the snapshot JSON")
def cmd_snapshot_dirty(args: argparse.Namespace) -> int:
    return _cmd_snapshot_dirty(args)


@app.command(
    "check-unlisted",
    help="Exit 1 if a path changed since the snapshot is missing from fix-results files_changed",
)
@app.argument("baseline", help="Snapshot JSON from snapshot-dirty")
@app.argument("fix_results", help="Path to fix-results.json")
def cmd_check_unlisted(args: argparse.Namespace) -> int:
    return _cmd_check_unlisted(args)


@app.command(
    "review-rounds",
    help="Fetch PR bot-review-round data and write per-PR JSON + summary",
)
@app.argument(
    "--prs",
    default=None,
    help="Comma-separated PR numbers; never thread-filtered unless --min-threads is given",
)
@app.argument(
    "--recent",
    type=int,
    default=None,
    metavar="N",
    help="The N most recent PRs by number, any state (1-200)",
)
@app.argument(
    "--out-dir",
    dest="out_dir",
    required=True,
    help="Directory to write pr<N>.json and summary.json",
)
@app.argument(
    "--min-threads",
    dest="min_threads",
    type=int,
    default=None,
    metavar="N",
    help="Drop PRs with fewer than N threads from summary.json (default: 15 with --recent, 0 with --prs)",
)
def cmd_review_rounds(args: argparse.Namespace) -> int:
    return _cmd_review_rounds(args)


@app.command(
    "count-sweep",
    help="Count lines matching a regex under repo-relative paths, no shell; prints {hits, files}",
)
@app.argument("--pattern", required=True, help="Python regex; never passed to a shell")
@app.argument(
    "--path",
    dest="paths",
    action="append",
    default=[],
    required=True,
    help="Repo-relative file or directory (repeatable); check-paths rules plus [A-Za-z0-9_][A-Za-z0-9._/-]*",
)
@app.argument(
    "--root",
    default=None,
    help="Repo root or a dir inside it; paths are relative to it (default: repo root)",
)
def cmd_count_sweep(args: argparse.Namespace) -> int:
    return _cmd_count_sweep(args)


@app.command(
    "count-blocking",
    help="Derive the blocking-finding count from sweep-findings.json; exit 2 on malformed input",
)
@app.argument("findings", help="Path to sweep-findings.json")
def cmd_count_blocking(args: argparse.Namespace) -> int:
    return _cmd_count_blocking(args)


@app.command(
    "merge-fix-results",
    help="Merge fix-results.json and refix-results.json into a combined file",
)
@app.argument("fix_results", help="Path to fix-results.json (primary fixer output)")
@app.argument("refix_results", help="Path to refix-results.json (regression-sweep fixer output)")
@app.argument("out", help="Path to write the merged JSON output")
def cmd_merge_fix_results(args: argparse.Namespace) -> int:
    return _cmd_merge_fix_results(args)
