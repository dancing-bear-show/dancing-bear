"""``github copilot`` and ``github run`` command groups."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from core.cli_errors import ExitCode
from core.cli_output import emit_one
from core.github import copilot as _copilot
from core.github import pulls as _pulls
from core.github import (
    resolve_owner_repo,
)
from core.github import review_cycle as _review_cycle

from .cli_app import _gh, _read_body, _repo, _repo_option, app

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
