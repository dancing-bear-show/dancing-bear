"""Shared helpers for the update-review-concerns rendered-prompt tests."""

from __future__ import annotations

import re
from pathlib import Path

from workflow.compiler import compile_workflow, match_when_expression
from workflow.dispatch import build_agent_prompt
from workflow.models import WorkflowDefinition, WorkflowManifest
from workflow.parser import parse_workflow

__all__ = [
    "_PLACEHOLDER_RE",
    "_PROMPT_FILE",
    "_REREVIEW_ONLY",
    "_ROOT",
    "_STEPS",
    "_TOPIC_STAGES",
    "_WORKFLOW",
    "_compile",
    "_jq_lines",
    "_procedure",
    "_prompts",
    "_running",
]

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = _ROOT / "workflows/code/update-review-concerns.yaml"
_PROMPT_FILE = _ROOT / "workflows/code/prompts/classify-rereview.md"

_TOPIC_STAGES = {
    "init",
    "fetch-findings",
    "fetch-review-threads",
    "cluster-gaps",
    "propose-concerns",
    "human-gate",
    "update-guides",
}
_REREVIEW_ONLY = {
    "fetch-round-history",
    "seed-class-list",
    "classify-rereview",
    "aggregate-rereview",
}
_PLACEHOLDER_RE = re.compile(r"\{[a-z_][a-z0-9_]*\}")


def _compile(**params: str) -> tuple[WorkflowDefinition, WorkflowManifest]:
    defn = parse_workflow(str(_WORKFLOW))
    return defn, compile_workflow(defn, project_root=_ROOT, trigger_params=params)


def _prompts(workspace: str, **params: str) -> dict[str, str]:
    defn, manifest = _compile(**params)
    return {
        name: build_agent_prompt(stage, defn.name, workspace)
        for name, stage in manifest.resolved_stages.items()
    }


def _running(**params: str) -> set[str]:
    defn, manifest = _compile(**params)
    effective = {**defn.trigger.params, **params}
    return {
        name
        for name, stage in manifest.resolved_stages.items()
        if stage.spec.when is None or match_when_expression(stage.spec.when, effective)
    }


def _jq_lines(prompt: str) -> list[str]:
    return [ln.strip() for ln in prompt.splitlines() if ln.strip().startswith("jq ")]


_STEPS = [
    "Does the diff list every input form the guard receives?",
    "Does each listed input form have its own test?",
]


def _procedure(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "trigger": "a function that rejects, filters or authorises input is added or modified in `src/**/*.py`",
        "steps": list(_STEPS),
        "evidence": "each input form, paired with the test that covers it",
    }
    return {**base, **over}
