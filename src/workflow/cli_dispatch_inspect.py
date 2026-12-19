"""Read-only inspection subcommand handlers for the workflow CLI.

Handles list, status, resume and check-params command handlers, plus the
stage-name helpers resume uses.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.cli_errors import CLIError, ExitCode
from core.cli_output import emit_rows
from workflow.cli_helpers import format_workflow_not_found
from workflow.models import StageStatus
from workflow.parser import parse_workflow

_TERMINAL_SUCCESS = frozenset(["success"])


def _stage_names_from_plan(workspace: Path) -> list[str]:
    """Extract ordered stage names from plan.json, or return [] if unavailable."""
    plan_path = workspace / "plan.json"
    if not plan_path.is_file():
        return []
    try:
        plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
        names: list[str] = []
        for group in plan_data.get("parallel_groups", []):
            names.extend(group.get("stages", []))
        return names
    except (json.JSONDecodeError, OSError):
        return []


def _stage_names_from_manifest(workspace: Path) -> list[str]:
    """Extract stage names from manifest.json parallel_groups."""
    manifest_path = workspace / "manifest.json"
    try:
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        names: list[str] = []
        for group in manifest_data.get("parallel_groups", []):
            if isinstance(group, list):
                names.extend(group)
        return names
    except (json.JSONDecodeError, OSError):
        return []


def _build_stage_row(name: str, status: StageStatus | None) -> dict[str, object]:
    """Build a resume table row for a single stage."""
    if status is None:
        return {"stage": name, "status": "-", "needs_run": "yes", "reason": "not yet attempted"}
    if status.value in _TERMINAL_SUCCESS:
        return {
            "stage": name,
            "status": status.value,
            "needs_run": "no",
            "reason": "already complete",
        }
    reason = "previous attempt failed" if status == StageStatus.failed else f"status={status.value}"
    return {"stage": name, "status": status.value, "needs_run": "yes", "reason": reason}


def _cmd_list(args: argparse.Namespace) -> int:
    """List available workflow definitions from workflows/ directory."""
    from workflow.cli_helpers import _EXCLUDED_SUBDIRS

    workflows_dir = Path.cwd() / "workflows"
    if not workflows_dir.is_dir():
        print("No workflows/ directory found in current directory.", file=sys.stderr)
        return 1

    rows = []
    for path in sorted(
        p
        for p in workflows_dir.rglob("*.yaml")
        if not _EXCLUDED_SUBDIRS.intersection(p.relative_to(workflows_dir).parts[:-1])
    ):
        rel = str(path.relative_to(Path.cwd()))
        try:
            defn = parse_workflow(path)
            rows.append(
                {
                    "file": rel,
                    "name": defn.name,
                    "version": defn.version,
                    "description": defn.description,
                    "stages": len(defn.stages),
                }
            )
        except ImportError as exc:
            # An import failure is an environment problem (e.g. missing PyYAML),
            # not a property of this file.  Surface it once as a hard error so
            # it can't be silently swallowed across all 40+ rows in the table.
            raise CLIError(
                f"Missing dependency '{exc.name}' (interpreter: {sys.executable}). "
                "Run 'make venv' and use the repo .venv interpreter.",
                ExitCode.ERROR,
            ) from exc
        except Exception:  # noqa: BLE001 # nosec B110 - per-file parse resilience: skip malformed YAML and continue listing
            rows.append(
                {
                    "file": rel,
                    "name": "?",
                    "version": "?",
                    "description": "(parse error)",
                    "stages": 0,
                }
            )

    if not rows:
        print("No workflow YAML files found in workflows/.", file=sys.stderr)
        return 1
    emit_rows(rows, fmt=args.format, headers=["file", "name", "version", "description", "stages"])
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    """Show status of a workflow run from its workspace directory."""
    from workflow.persistence import list_stage_results

    workspace = Path(args.workspace_dir)
    if not workspace.is_dir():
        print(
            format_workflow_not_found(args.workspace_dir, label="workspace"),
            file=sys.stderr,
        )
        return 1

    results = list_stage_results(workspace)
    if not results:
        print(f"No stage results found in {workspace}.", file=sys.stderr)
        return 1
    rows: list[dict[str, object]] = [
        {
            "index": sr.stage_index,
            "stage": sr.stage_name,
            "status": sr.status.value,
            "duration_ms": sr.duration_ms,
            "errors": "; ".join(sr.errors) or "-",
        }
        for sr in results
    ]
    emit_rows(rows, fmt=args.format, headers=["index", "stage", "status", "duration_ms", "errors"])
    return 0


def _cmd_check_params(args: argparse.Namespace) -> int:
    """Validate params read from a JSON file the engine wrote.

    The value under test is NEVER taken from the command line -- only the
    engine-controlled path to the JSON file is. See workflow/param_guard.py
    for why any shell-embedding guard is defeatable.

    Exit status is the contract: 0 accepted, 1 rejected or unreadable.

    With ``--print NAME`` the accepted value is additionally written to stdout
    so a caller can capture it into a shell variable. Nothing is printed
    unless every check passed -- see ``select_printable`` for why the name
    must itself be one of the ``--check`` names.
    """
    from workflow.param_guard import check_params, load_params, parse_check, select_printable

    try:
        checks = [parse_check(spec) for spec in args.check]
    except ValueError as exc:
        print(f"check-params: {exc}", file=sys.stderr)
        return 1

    key = None if args.top_level else "trigger_params"
    try:
        params = load_params(args.file, key=key)
    except ValueError as exc:
        print(f"check-params: {exc}", file=sys.stderr)
        return 1

    result = check_params(params, checks)
    if not result.ok:
        for failure in result.failures:
            print(f"check-params: {failure}", file=sys.stderr)
        return 1

    if args.print_param is None:
        return 0

    try:
        value = select_printable(args.print_param, params, checks)
    except ValueError as exc:
        print(f"check-params: {exc}", file=sys.stderr)
        return 1

    # No trailing newline: $(...) strips one, but a caller redirecting to a
    # file would otherwise get a value that differs from the manifest's.
    sys.stdout.write(value)
    return 0


def _cmd_resume(args: argparse.Namespace) -> int:
    """Show which stages need re-running in a workspace."""
    from workflow.persistence import list_stage_results, read_manifest

    workspace = Path(args.workspace_dir)
    if not workspace.is_dir():
        print(
            format_workflow_not_found(args.workspace_dir, label="workspace"),
            file=sys.stderr,
        )
        return 1

    if read_manifest(workspace) is None:
        print(f"No manifest.json found in {workspace}.", file=sys.stderr)
        return 1

    stage_names = _stage_names_from_plan(workspace) or _stage_names_from_manifest(workspace)

    existing: dict[str, StageStatus] = {
        sr.stage_name: sr.status for sr in list_stage_results(workspace)
    }

    if not stage_names:
        stage_names = sorted(existing.keys())

    rows: list[dict[str, object]] = [
        _build_stage_row(name, existing.get(name)) for name in stage_names
    ]
    has_pending = any(r["needs_run"] == "yes" for r in rows)

    emit_rows(rows, fmt=args.format, headers=["stage", "status", "needs_run", "reason"])
    return 2 if has_pending else 0
