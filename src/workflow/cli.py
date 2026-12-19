"""Workflow engine CLI — entry point.

``main`` lives here. The ``CLIApp`` wiring is in ``cli_app``; subcommand
registrations are in ``cli_commands``, ``cli_commands_review`` and
``cli_commands_groups`` (imported below for their registration side effect,
in the order ``--help`` lists commands); handlers are in the ``cli_dispatch*``
and ``cli_compile`` modules. Import anything else from the module that
defines it.

Built on ``core.cli_framework.CLIApp``, matching the pattern used by the other
domain CLIs (mail, calendar, schedule, resume, phone, whatsapp, desk, wifi,
maker, apple_music).

Engine-specific verb conventions: this domain uses ``run`` (not ``apply``) and
``lint`` (not ``verify``) to match workflow engine terminology.  These names
are part of the public CLI surface and are an intentional naming deviation
from the general assistant convention documented in DESIGN_CRITERIA.md — this
is purely a naming choice, not a framework deviation.
"""

from __future__ import annotations

import sys

import workflow.cli_commands  # noqa: F401 - registers the engine subcommands
import workflow.cli_commands_groups  # noqa: F401 - registers the sweep-record and fleet groups
import workflow.cli_commands_review  # noqa: F401 - registers the review/fix-gate subcommands
from core.cli_errors import ExitCode
from workflow.cli_app import _lazy_agentic, app, assistant


def _no_command_usage() -> int:
    """Preserve the legacy no-subcommand behavior (one-line usage to
    stderr, ExitCode.USAGE) rather than CLIApp's default (full --help),
    since this is a public CLI surface.  The name list is derived from the
    registered commands so a new subcommand cannot be left out."""
    names = [name for name, cmd in app._commands.items() if cmd.parent is None]
    names.extend(app._groups)
    print(f"Usage: workflow {{{','.join(names)}}} [options]", file=sys.stderr)
    return ExitCode.USAGE


def main(argv: list[str] | None = None) -> int:
    """Workflow CLI entry point."""
    return app.run_with_assistant(
        assistant,
        emit_func=lambda fmt, compact: _lazy_agentic()(fmt, compact),
        argv=argv,
        on_no_command=_no_command_usage,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
