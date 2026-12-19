"""Shared CLIApp wiring for the workflow CLI.

Owns the ``app`` and ``assistant`` singletons, the shared argument helpers
and the one-dict emitter. Subcommands register on ``app`` from the
cli_commands* modules; ``cli.main`` runs it.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from core.assistant import BaseAssistant
from core.cli_errors import CLIError
from core.cli_framework import CLIApp
from core.cli_output import emit_one
from core.yamlio import dump_yaml_text
from workflow.meta import META

# Shared with the cli_commands* registration modules and the cli_dispatch*
# and cli_compile handlers.
__all__ = ["_PATH_HELP", "_emit_one", "_format_kwargs", "_lazy_agentic", "app", "assistant"]

_PATH_HELP = "Path to workflow YAML file"


def _format_kwargs(
    *,
    formats: list[str] | None = None,
    default: str = "table",
) -> dict[str, Any]:
    """Build the shared kwargs for a per-command ``--format/-f`` argument.

    Each subcommand has its own choices/default, so this is spread into
    ``@app.argument("--format", "-f", **_format_kwargs(...))`` rather than
    mutating an ``argparse.ArgumentParser`` directly (CLIApp does not expose
    one until after ``@app.command`` registers the function).
    """
    choices = formats or ["table", "json", "yaml"]
    return {
        "choices": choices,
        "default": default,
        "help": f"Output format (default: {default})",
    }


def _emit_one(data: dict, *, fmt: str = "table") -> None:
    """Emit a single dict — delegates to core.cli_output.emit_one for json/jsonl;
    falls back to key: value text for table/yaml formats."""
    if fmt in ("json", "jsonl"):
        emit_one(data, fmt=fmt)
    elif fmt == "yaml":
        try:
            print(dump_yaml_text(data, sort_keys=True).rstrip())
        except CLIError:
            emit_one(data, fmt="json")
    else:
        for k, v in data.items():
            print(f"{k}: {v}")


app = CLIApp("workflow", "Workflow engine CLI.", add_common_args=False)

assistant = BaseAssistant(META.app_id, META.agentic_fallback)


@lru_cache(maxsize=1)
def _lazy_agentic():
    from .agentic import emit_agentic_context

    return emit_agentic_context
