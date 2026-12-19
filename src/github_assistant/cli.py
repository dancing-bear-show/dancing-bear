"""GitHub CLI entry point; command groups register from the ``cli_*`` modules.

See ``cli_app`` for the shared conventions (``--repo``, ``--body-file``).
"""

from __future__ import annotations

import importlib
from functools import lru_cache

from .cli_app import app, assistant

# Import order is registration order, which is the order groups appear in --help.
_COMMAND_MODULES = ("cli_threads", "cli_pr", "cli_copilot")
for _module in _COMMAND_MODULES:
    importlib.import_module(f"{__package__}.{_module}")


@lru_cache(maxsize=1)
def _lazy_agentic():
    from . import agentic as _agentic

    return _agentic.emit_agentic_context


def main(argv: list[str] | None = None) -> int:
    """Entry point for the GitHub CLI."""
    return app.run_with_assistant(
        assistant,
        emit_func=lambda fmt, compact: _lazy_agentic()(fmt, compact),
        argv=argv,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
