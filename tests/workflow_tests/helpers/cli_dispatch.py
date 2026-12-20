"""Shared fixtures for the cli_dispatch test modules."""

from __future__ import annotations

from tests.workflow_tests.helpers.factories import write_yaml

__all__ = [
    "_MINIMAL_YAML",
    "_write_yaml",
]

# ---------------------------------------------------------------------------
# Minimal YAML workflow fixture
# ---------------------------------------------------------------------------

_MINIMAL_YAML = """\
name: test-wf
version: "0.1.0"
description: "Minimal test workflow"
trigger:
  source: manual
stages:
  - name: gather
    kind: gather
    description: "Gather stage"
    agent:
      role: researcher
"""


def _write_yaml(tmp_dir: str, content: str, name: str = "wf.yaml") -> str:
    """Write YAML content to a temp file and return its path as a string."""
    return str(write_yaml(tmp_dir, content, name))
