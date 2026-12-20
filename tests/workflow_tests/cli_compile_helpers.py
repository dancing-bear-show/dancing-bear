"""Shared YAML fixtures for the workflow.cli_compile test modules."""

from __future__ import annotations

__all__ = [
    "_MINIMAL_YAML",
]


# ---------------------------------------------------------------------------
# Minimal YAML fixture
# ---------------------------------------------------------------------------

_MINIMAL_YAML = """\
name: compile-test-wf
version: "0.1.0"
description: "Compile test workflow"
trigger:
  source: manual
stages:
  - name: gather
    kind: gather
    description: "Gather"
    agent:
      role: researcher
"""
