"""Lint check: ``./bin/<cli> <subcommand>`` patterns in stage descriptions.

With ``check_commands=True`` the workflow linter probes each distinct
``(cli, subcommand)`` pair a stage description mentions and warns when the
binary or subcommand does not exist. Probing runs the binary with ``--help``.
"""

from __future__ import annotations

import re
from pathlib import Path

from core.process import run_binary

from .linter_types import LintResult, LintWarning

_CLI_CMD_RE = re.compile(r"\./bin/([a-z-]+)\s+([a-z-]+)")

# CLIs whose subcommands don't support --help after the subcommand.
_CLI_NO_HELP_ALLOWLIST: dict[str, set[str]] = {
    "docs": {"search", "get-page", "publish-markdown"},
    "telemetry": {"sessions", "history", "summary"},
    "llm": {"familiarize", "auth-verify"},
}


def _check_cli_commands(defn: object, result: LintResult) -> None:
    """Append warnings for ./bin/<cli> <subcommand> patterns that cannot be validated."""
    from workflow.models import WorkflowDefinition

    if not isinstance(defn, WorkflowDefinition):
        return

    stage_for: dict[tuple[str, str], str] = {}
    for stage in defn.stages:
        for cli, sub in _CLI_CMD_RE.findall(stage.description):
            stage_for.setdefault((cli, sub), stage.name)

    for (cli, sub), stage_name in stage_for.items():
        warning = _validate_cli_command(cli, sub, stage_name)
        if warning is not None:
            result.warnings.append(warning)


def _cmd_warning(stage_name: str, message: str) -> LintWarning:
    """Build a LintWarning for a CLI command check."""
    return LintWarning(stage=stage_name, field="description", message=message)


def _validate_cli_command(cli: str, sub: str, stage_name: str) -> LintWarning | None:
    """Probe a single (cli, subcommand) pair and return a warning if it is invalid."""
    bin_path = Path("./bin") / cli
    not_found = f"command not found: ./bin/{cli} {sub}"

    allowlisted_subs = _CLI_NO_HELP_ALLOWLIST.get(cli)
    if allowlisted_subs is not None and sub in allowlisted_subs:
        return _cmd_warning(stage_name, not_found) if not bin_path.exists() else None

    run = run_binary([str(bin_path), sub, "--help"], timeout=3, errors="replace")
    if isinstance(run.exec_error, FileNotFoundError):
        return _cmd_warning(stage_name, not_found)
    if run.exec_error is not None:
        reason = run.exec_error.__class__.__name__
        return _cmd_warning(stage_name, f"command validation skipped ({reason}): ./bin/{cli} {sub}")
    if run.timed_out:
        return _cmd_warning(stage_name, f"command validation skipped (timeout): ./bin/{cli} {sub}")

    combined = run.stdout + run.stderr
    if not run.ok and _looks_like_invalid_subcommand(combined):
        return _cmd_warning(stage_name, not_found)
    return None


def _looks_like_invalid_subcommand(output: str) -> bool:
    """Return True when subprocess output indicates the subcommand does not exist."""
    lowered = output.lower()
    return "unrecognized arguments" in lowered or "invalid choice" in lowered
