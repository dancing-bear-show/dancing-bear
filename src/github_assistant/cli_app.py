"""GitHub CLI over ``core.github``.

Handlers are thin: parse args, read body files, call ``core.github``, print
JSON. The interesting invariants (pagination, response verification, run-marker
idempotency) live in ``core.github`` and are tested there; this module tests
the wiring (argv shape, exit codes, body-file routing).

Every subcommand shares:

* ``--repo OWNER/NAME`` — defaults to the current checkout, resolved with
  ``gh repo view`` inside ``core.github.repo.resolve_owner_repo``. The
  exceptions are ``threads comments|reply|resolve``: they address a thread by
  its GraphQL node id, which is global, so they take no ``--repo`` rather than
  accept one they would ignore;
* ``client()`` from ``core.github`` — scrubs ``GITHUB_TOKEN`` so a stale export
  cannot silently override gh's keyring credentials.

Bodies (replies, PR bodies, comments) are always taken from a file path
(``--body-file PATH``, ``-`` for stdin), never from an argv string. That is the
whole point of the CLI: review-derived text never passes through a shell.

Code needing the full command tree must import ``app`` from
``github_assistant.cli`` (which imports the cli_threads/cli_pr/cli_copilot
modules for their registration side effects), not from ``cli_app``, or the app
has no commands registered.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from core.assistant import BaseAssistant
from core.cli_errors import CLIError, ExitCode
from core.cli_framework import CLIApp
from core.cli_framework_types import CommandFunc
from core.cli_output import emit_one
from core.github import (
    GhCLI,
    client,
    resolve_owner_repo,
)

from .meta import META

assistant = BaseAssistant(META.app_id, META.agentic_fallback)

app = CLIApp(
    "github",
    "GitHub porcelain over core.github",
    add_common_args=False,  # own flag set; --output would collide with --out
)


def _read_body(path: str, *, option: str = "--body-file") -> str:
    """Read a body (or title) file. ``-`` means stdin.

    The whole point of ``--body-file`` is that review-derived text never
    reaches an argv, so this helper deliberately reads the *literal* file
    content: no shell expansion, no stripping of a leading ``@``, no
    interpretation whatsoever. ``option`` names the flag in the error, so a
    bad --title-file is reported as --title-file.
    """
    if path == "-":
        return sys.stdin.read()
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CLIError(f"cannot read {option} {path}: {exc}", ExitCode.USAGE) from exc


def _write_or_print(path: str | None, text: str) -> None:
    """Write to a caller-named path (creating parent dirs) or stdout."""
    if not path:
        print(text, end="" if text.endswith("\n") else "\n")
        return
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


def _gh() -> GhCLI:
    """Every subcommand uses the token-scrubbed client."""
    return client()


def _repo_option() -> Callable[[CommandFunc], CommandFunc]:
    """The ``--repo`` argument shared by every repo-scoped subcommand."""
    return app.argument("--repo", help="OWNER/NAME (defaults to current checkout)")


def _repo(args: argparse.Namespace) -> str | None:
    """Common ``--repo`` argument, threaded through unchanged."""
    return getattr(args, "repo", None) or None


# ---- top-level: repo --------------------------------------------------------


@app.command("repo", help="Print owner/name for --repo or the current checkout")
@_repo_option()
@app.argument("--format", choices=("text", "json"), default="text", help="Output format")
def cmd_repo(args: argparse.Namespace) -> int:
    owner, name = resolve_owner_repo(_gh(), _repo(args))
    if args.format == "json":
        emit_one({"owner": owner, "name": name, "nameWithOwner": f"{owner}/{name}"})
    else:
        print(f"{owner}/{name}")
    return ExitCode.SUCCESS


# ---- threads group ----------------------------------------------------------
