"""Handler for ``render-dispatch``: write each stage's rendered prompt to dispatch/.

Recompiles the workflow named in a run workspace's manifest.json and writes
``dispatch/<NNN>-<stage>.json`` (the full dispatch instruction) and
``dispatch/<NNN>-<stage>.prompt.md`` (its prompt).  Nothing else in the
workspace is touched, so no stage looks run.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from core.cli_errors import CLIError, ExitCode
from core.cli_output import emit_rows, normalize_for_output
from core.fileutil import atomic_write_json, atomic_write_text
from workflow.cli_dispatch import _load_manifest
from workflow.cli_dispatch_inspect import _stage_names_from_plan
from workflow.cli_lifecycle import _workspace_or_none
from workflow.dispatch import build_dispatch_instruction
from workflow.models import ResolvedStage


@dataclass(frozen=True)
class RenderedStage:
    """One stage's rendered dispatch files."""

    stage: str
    index: int
    agent_type: str
    prompt_chars: int
    json_path: Path
    prompt_path: Path


def _read_manifest_json(workspace: Path) -> dict[str, object]:
    """Load manifest.json as an object; raise CLIError if unreadable."""
    try:
        data = json.loads((workspace / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CLIError(f"Cannot read {workspace}/manifest.json: {exc}", ExitCode.ERROR) from exc
    if not isinstance(data, dict):
        raise CLIError(f"{workspace}/manifest.json is not a JSON object", ExitCode.ERROR)
    return data


def _select_stages(resolved: dict[str, ResolvedStage], wanted: list[str]) -> list[ResolvedStage]:
    """Stages to render, in plan order; raise CLIError naming an unknown --stage."""
    for name in wanted:
        if name not in resolved:
            raise CLIError(f"Unknown stage: {name}", ExitCode.ERROR)
    chosen = [st for name, st in resolved.items() if not wanted or name in wanted]
    return sorted(chosen, key=lambda st: st.index)


def _check_plan_matches(workspace: Path, resolved: dict[str, ResolvedStage]) -> None:
    """Raise CLIError if the recompiled stages differ from the workspace plan.json.

    The compiler assigns ``index`` by flattening the parallel groups in order, and
    plan.json stores those same groups, so the flattened plan order must equal the
    recompiled stages sorted by index.  Comparing ordered lists therefore catches
    add, remove, rename and reorder (an index change that renames dispatch files).

    A missing or unreadable plan.json skips the check: init-workspace always
    writes one, but workspaces created before that may not have it.
    """
    planned = _stage_names_from_plan(workspace)
    if not planned:
        return
    current = [st.spec.name for st in sorted(resolved.values(), key=lambda st: st.index)]
    if planned != current:
        raise CLIError(
            f"Workflow YAML changed since init-workspace: plan.json stages {planned} "
            f"!= recompiled stages {current}",
            ExitCode.ERROR,
        )


def _write_stage(stage: ResolvedStage, workflow_name: str, workspace: Path) -> RenderedStage:
    """Write one stage's dispatch .json and .prompt.md files."""
    instruction = build_dispatch_instruction(stage, workflow_name, workspace)
    out_dir = workspace / "dispatch"
    out_dir.mkdir(exist_ok=True)
    stem = f"{stage.index:03d}-{stage.spec.name}"
    json_path = out_dir / f"{stem}.json"
    prompt_path = out_dir / f"{stem}.prompt.md"
    prompt = str(instruction["prompt"])
    atomic_write_json(json_path, normalize_for_output(instruction))
    atomic_write_text(prompt_path, prompt)
    return RenderedStage(
        stage=stage.spec.name,
        index=stage.index,
        agent_type=str(instruction["agent_type"]),
        prompt_chars=len(prompt),
        json_path=json_path,
        prompt_path=prompt_path,
    )


def _cmd_render_dispatch(args: argparse.Namespace) -> int:
    """Render dispatch files for the run's stages; exit 1 on a bad workspace or stage."""
    workspace = _workspace_or_none(args.workspace_dir)
    if workspace is None:
        return ExitCode.ERROR
    workspace = workspace.resolve()
    try:
        manifest_data = _read_manifest_json(workspace)
        yaml_path = str(manifest_data.get("yaml_path") or "")
        if not yaml_path:
            raise CLIError(f"{workspace}/manifest.json has no yaml_path", ExitCode.ERROR)
        params = manifest_data.get("trigger_params")
        defn, manifest = _load_manifest(
            yaml_path,
            trigger_params=params if isinstance(params, dict) and params else None,
        )
        _check_plan_matches(workspace, manifest.resolved_stages)
        stages = _select_stages(manifest.resolved_stages, args.stage or [])
    except CLIError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return ExitCode.ERROR
    rendered = [_write_stage(st, defn.name, workspace) for st in stages]
    if args.format == "json":
        rows: list[dict[str, object]] = [
            {
                "stage": r.stage,
                "index": r.index,
                "agent_type": r.agent_type,
                "prompt_chars": r.prompt_chars,
                "json_path": str(r.json_path),
                "prompt_path": str(r.prompt_path),
            }
            for r in rendered
        ]
        emit_rows(rows, fmt="json")
    else:
        for r in rendered:
            print(f"{r.index:03d} {r.stage} {r.agent_type} {r.prompt_chars}")
    return ExitCode.SUCCESS
