"""Shared --publish flags for generator CLIs (slides, sheets, diagrams).

Side-effect free: nothing from ``drive`` is imported at module load, because
importing it builds the drive CLIApp. ``publish_if_requested`` imports it
lazily, only when ``--publish`` is set.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from core.cli_errors import ExitCode

if TYPE_CHECKING:
    from core.cli_framework import CLIApp

F = TypeVar("F", bound=Callable[..., Any])

PUBLISH_TARGET = "google"

PUBLISH_ARGS: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (
        ("--publish",),
        {"choices": (PUBLISH_TARGET,), "default": None, "help": "Upload result to Google Drive"},
    ),
    (("--folder-id",), {"help": "With --publish: target folder ID"}),
    (
        ("--update",),
        {"dest": "update_file_id", "help": "With --publish: update this file ID in place"},
    ),
    (("--profile",), {"help": "Profile [drive.<name>] in credentials.ini"}),
    (
        ("--publish-dry-run",),
        {
            "dest": "publish_dry_run",
            "action": "store_true",
            "help": "With --publish: print the plan; make no API calls",
        },
    ),
)


@dataclass(frozen=True)
class PublishOptions:
    """Publish settings parsed from CLI args."""

    publish: str | None = None
    folder_id: str | None = None
    update_file_id: str | None = None
    profile: str | None = None
    dry_run: bool = False

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> PublishOptions:
        return cls(
            publish=getattr(args, "publish", None),
            folder_id=getattr(args, "folder_id", None),
            update_file_id=getattr(args, "update_file_id", None),
            profile=getattr(args, "profile", None),
            dry_run=bool(getattr(args, "publish_dry_run", False)),
        )


def publish_options(app: CLIApp) -> Callable[[F], F]:
    """Decorator registering the shared publish flags; place closest to ``def``."""

    def decorator(func: F) -> F:
        app.add_arguments(PUBLISH_ARGS)
        return func

    return decorator


def check_publish_args(args: argparse.Namespace) -> int:
    """0 if the flag combination is valid, else ExitCode.USAGE after a stderr message."""
    opts = PublishOptions.from_args(args)
    if opts.publish is None:
        orphans = [
            flag
            for flag, value in (
                ("--folder-id", opts.folder_id),
                ("--update", opts.update_file_id),
                ("--profile", opts.profile),
                ("--publish-dry-run", opts.dry_run),
            )
            if value is not None and value is not False
        ]
        if orphans:
            print(f"Error: {', '.join(orphans)} requires --publish", file=sys.stderr)
            return int(ExitCode.USAGE)
        return 0
    for flag, value in (("--folder-id", opts.folder_id), ("--update", opts.update_file_id)):
        if value is not None and not value.strip():
            print(f"Error: {flag} must not be empty", file=sys.stderr)
            return int(ExitCode.USAGE)
    if opts.update_file_id is not None and opts.folder_id is not None:
        print("Error: give only one of --update or --folder-id", file=sys.stderr)
        return int(ExitCode.USAGE)
    return 0


def publish_if_requested(path: str, convert: str | None, args: argparse.Namespace) -> int:
    """Upload ``path`` when --publish is set; otherwise return 0 untouched."""
    if PublishOptions.from_args(args).publish is None:
        return 0
    from drive.publish import publish_generated

    return publish_generated(path, convert, args)
