"""Shared helpers for the review-fix-threads rendered-prompt tests."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from workflow.compiler import compile_workflow
from workflow.dispatch import build_agent_prompt
from workflow.parser import parse_workflow

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = _ROOT / "workflows/code/review-fix-threads.yaml"


def _prompts(**params: str) -> dict[str, str]:
    defn = parse_workflow(str(_WORKFLOW))
    manifest = compile_workflow(
        defn, project_root=_ROOT, trigger_params={"pr_number": "405", **params}
    )
    with tempfile.TemporaryDirectory() as ws:
        return {
            name: build_agent_prompt(stage, defn.name, ws)
            for name, stage in manifest.resolved_stages.items()
        }


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)
