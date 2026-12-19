"""Engine subcommand registrations for the workflow CLI.

Registers parse, compile, run, lint, list, status, init-workspace,
render-dispatch, resume, set-state and seed-pr-lifecycle (plus parse-overview, check-paths and
select-concerns) on ``cli_app.app``, in that order: registration order is
the order ``--help`` lists them.
"""

from __future__ import annotations

import argparse

from workflow.cli_app import _PATH_HELP, _format_kwargs, app
from workflow.cli_compile import _cmd_compile
from workflow.cli_dispatch import _cmd_init_workspace, _cmd_lint, _cmd_parse, _cmd_run
from workflow.cli_dispatch_gate import _cmd_check_paths
from workflow.cli_dispatch_inspect import _cmd_list, _cmd_resume, _cmd_status
from workflow.cli_dispatch_review import _cmd_parse_overview
from workflow.cli_dispatch_sweep import _cmd_select_concerns
from workflow.cli_lifecycle import _cmd_seed_pr_lifecycle, _cmd_set_state
from workflow.cli_render import _cmd_render_dispatch
from workflow.models import StageStatus
from workflow.set_state import DEFAULT_PR_FRAGMENT


@app.command("parse", help="Parse a workflow YAML and display its structure")
@app.argument("path", help=_PATH_HELP)
@app.argument("--format", "-f", **_format_kwargs(default="table"))
def cmd_parse(args: argparse.Namespace) -> int:
    return _cmd_parse(args)


@app.command("compile", help="Parse + compile, showing the execution plan")
@app.argument("path", help=_PATH_HELP)
@app.argument(
    "--no-compile-cache",
    action="store_true",
    dest="no_cache",
    help="Bypass the sha256-keyed compile cache and re-compile from YAML",
)
@app.argument(
    "--params",
    action="append",
    default=[],
    metavar="key=value",
    help="Trigger parameter overrides (repeatable) — affects when/will_run",
)
@app.argument("--format", "-f", **_format_kwargs(default="table"))
def cmd_compile(args: argparse.Namespace) -> int:
    return _cmd_compile(args)


@app.command("run", help="Parse + compile + execute a workflow")
@app.argument("path", help=_PATH_HELP)
@app.argument(
    "--execute", action="store_true", help="Actually run the workflow (default is dry-run)"
)
@app.argument("--workspace", help="Override workspace base directory")
@app.argument(
    "--params",
    action="append",
    default=[],
    metavar="key=value",
    help="Trigger parameter overrides (repeatable)",
)
@app.argument("--run-id", help="Custom run ID")
@app.argument("--format", "-f", **_format_kwargs(default="table"))
def cmd_run(args: argparse.Namespace) -> int:
    return _cmd_run(args)


@app.command("lint", help="Validate workflow YAML structure without running it")
@app.argument("file", help="Path to workflow YAML file")
@app.argument(
    "--strict",
    action="store_true",
    help="Treat warnings as errors (exit non-zero if any warnings exist)",
)
@app.argument(
    "--check-commands",
    action="store_true",
    dest="check_commands",
    help="Validate ./bin/<cli> <subcommand> patterns by probing each binary",
)
@app.argument("--format", "-f", **_format_kwargs(default="yaml"))
def cmd_lint(args: argparse.Namespace) -> int:
    return _cmd_lint(args)


@app.command("list", help="List available workflow definitions")
@app.argument("--format", "-f", **_format_kwargs(default="table"))
def cmd_list(args: argparse.Namespace) -> int:
    return _cmd_list(args)


@app.command(
    "parse-overview",
    help="Parse Copilot ccr-overview-v2 review bodies into structured findings",
)
@app.argument("threads_json", help="Path to threads.json from the pr-review-threads fragment")
@app.argument("--pr", dest="pr_number", default="", help="PR number, recorded in the output")
@app.argument("--out", dest="out_path", default="", help="Write JSON here (default: stdout)")
@app.argument(
    "--all-claude-reviews",
    dest="all_claude_reviews",
    action="store_true",
    help="Emit only comment objects for every finished @claude review's findings",
)
def cmd_parse_overview(args: argparse.Namespace) -> int:
    return _cmd_parse_overview(args)


@app.command(
    "check-paths",
    help="Exit non-zero if any path escapes the repo or is protected (.git, .github, .claude, .envrc)",
)
@app.argument("paths", nargs="+", help="Repo-relative paths to check")
def cmd_check_paths(args: argparse.Namespace) -> int:
    return _cmd_check_paths(args)


@app.command(
    "select-concerns",
    help="Select concern guides for given file paths and optional task type",
)
@app.argument("--paths", nargs="*", default=[], metavar="PATH", help="File paths to evaluate")
@app.argument(
    "--paths-file",
    dest="paths_file",
    default="",
    help="Newline-delimited file of paths (- for stdin)",
)
@app.argument(
    "--task-type",
    dest="task_type",
    default="",
    help="Task type: a task_type_rules key in concerns/selection.yaml",
)
@app.argument(
    "--format", "-f", choices=["text", "json"], default="text", help="Output format (default: text)"
)
def cmd_select_concerns(args: argparse.Namespace) -> int:
    return _cmd_select_concerns(args)


@app.command("status", help="Show status of a workflow run")
@app.argument("workspace_dir", help="Workspace directory of the run")
@app.argument("--format", "-f", **_format_kwargs(default="table"))
def cmd_status(args: argparse.Namespace) -> int:
    return _cmd_status(args)


@app.command(
    "init-workspace",
    help="Create workspace dir, write manifest.json + plan.json, print workspace path",
)
@app.argument("path", help=_PATH_HELP)
@app.argument(
    "--run-id", dest="run_id", default="", help="Custom run ID (auto-generated if omitted)"
)
@app.argument("--base-dir", dest="base_dir", default="", help="Base directory for workspace")
@app.argument(
    "--params",
    action="append",
    default=[],
    metavar="key=value",
    help="Trigger parameter overrides (repeatable)",
)
def cmd_init_workspace(args: argparse.Namespace) -> int:
    return _cmd_init_workspace(args)


@app.command(
    "render-dispatch",
    help="Write per-stage dispatch/<NNN>-<stage>.json + .prompt.md (renders prompts; not run --execute)",
)
@app.argument("workspace_dir", help="Workspace directory of the run")
@app.argument(
    "--stage",
    action="append",
    default=[],
    metavar="NAME",
    help="Render only this stage (repeatable; default: all)",
)
@app.argument("--format", "-f", **_format_kwargs(formats=["text", "json"], default="text"))
def cmd_render_dispatch(args: argparse.Namespace) -> int:
    return _cmd_render_dispatch(args)


@app.command(
    "resume",
    help="Show which stages need re-running (exit 0 if all done, exit 2 if stages remain)",
)
@app.argument("workspace_dir", help="Workspace directory of the run to resume")
@app.argument("--format", "-f", **_format_kwargs(default="table"))
def cmd_resume(args: argparse.Namespace) -> int:
    return _cmd_resume(args)


@app.command(
    "set-state",
    help="Write a stage-result marker for a stage finished outside the orchestrator",
)
@app.argument("workspace_dir", help="Workspace directory of the run")
@app.argument("stage_name", help="Stage name to mark; must be in the run's plan")
@app.argument(
    "--status",
    default="success",
    choices=[s.value for s in StageStatus],
    help="Status to record (default: success)",
)
@app.argument("--data", default="", metavar="JSON", help="JSON object stored as the result's data")
@app.argument(
    "--stage-index",
    dest="stage_index",
    type=int,
    default=None,
    metavar="N",
    help="Marker index (default: max existing + 1, so it outranks older markers)",
)
@app.argument("--note", default=None, help="Free text stored in metadata.note")
@app.argument(
    "--format", "-f", **_format_kwargs(formats=["json", "yaml", "table"], default="table")
)
def cmd_set_state(args: argparse.Namespace) -> int:
    return _cmd_set_state(args)


@app.command(
    "seed-pr-lifecycle",
    help="Mark every stage of an included PR fragment success for one PR",
)
@app.argument("workspace_dir", help="Workspace directory of the run")
@app.argument("prefix", help="Include prefix of the fragment's stages (e.g. 'pr' for pr-open-pr)")
@app.argument("--pr", dest="pr_number", type=int, required=True, help="PR number")
@app.argument("--url", default=None, help="PR URL, stored on the open-pr stage")
@app.argument("--note", default=None, help="Free text stored in metadata.note on every stage")
@app.argument(
    "--fragment",
    default="",
    metavar="PATH",
    help=f"Fragment whose stages to seed (default: {DEFAULT_PR_FRAGMENT})",
)
@app.argument("--format", "-f", **_format_kwargs(formats=["json", "csv", "table"], default="table"))
def cmd_seed_pr_lifecycle(args: argparse.Namespace) -> int:
    return _cmd_seed_pr_lifecycle(args)
