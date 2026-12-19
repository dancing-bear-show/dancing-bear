"""Shared constants for the telemetry package."""

from __future__ import annotations

from core.paths import claude_home

__all__ = ["CONFIG_PATH"]

# Menubar/pricing config file — cost_multiplier, budget, and display settings.
CONFIG_PATH = claude_home() / "claudestats.json"
