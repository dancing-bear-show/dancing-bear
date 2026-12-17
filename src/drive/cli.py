"""Drive CLI: upload, mkdir, share, list. Mutating commands support --dry-run."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from core.assistant import BaseAssistant
from core.cli_errors import CLIError, ExitCode
from core.cli_framework import CLIApp
from core.cli_output import emit_rows

from .client import (
    ANYONE_ROLES,
    CONVERT_TARGETS,
    DEFAULT_ROLE,
    ROLES,
    DriveClient,
    DriveError,
    guess_mime,
)
from .meta import META

assistant = BaseAssistant(META.app_id, META.agentic_fallback)

app = CLIApp(
    "drive",
    "Upload, organize, and share files on Google Drive",
    add_common_args=False,  # per-command flags; --format here is a row format, not -o text|json
)

_FORMATS = ("json", "table", "csv", "yaml")
_SHARE_ANYONE = "anyone"
_UPLOAD_COLUMNS = ["action", "id", "name", "webViewLink", "shared"]
_ERROR_COLUMNS = ["path", "error"]
_PLAN_COLUMNS = ["action", "path", "name", "mime", "folder", "convert", "overwrite", "share"]

_PROFILE_ARG: tuple[tuple[str, ...], dict[str, Any]] = (
    ("--profile", "-p"),
    {"help": "Profile [drive.<name>] in credentials.ini"},
)
_FORMAT_ARG: tuple[tuple[str, ...], dict[str, Any]] = (
    ("--format",),
    {"choices": _FORMATS, "default": "json", "help": "Output format"},
)
_DRY_RUN_ARG: tuple[tuple[str, ...], dict[str, Any]] = (
    ("--dry-run",),
    {"action": "store_true", "help": "Print the plan; make no API calls"},
)


@lru_cache(maxsize=1)
def _lazy_agentic() -> Callable[[str, bool], int]:
    from . import agentic as _agentic

    return _agentic.emit_agentic_context


def _command(
    name: str, help_text: str, *, mutating: bool
) -> Callable[[Callable[..., int]], Callable[..., int]]:
    """Register a subcommand carrying the shared --profile/--format (and --dry-run) flags."""

    def decorator(func: Callable[..., int]) -> Callable[..., int]:
        shared = [_PROFILE_ARG, _FORMAT_ARG] + ([_DRY_RUN_ARG] if mutating else [])
        app.add_arguments(shared)
        return app.command(name, help=help_text)(func)

    return decorator


def _open_client(args: argparse.Namespace) -> DriveClient:
    """Authenticate and build the client. Lazy so --help and --dry-run need no Google libs."""
    from .auth import build_service, resolve_paths

    return DriveClient(build_service(resolve_paths(args.profile)))


def _usage(message: str) -> DriveError:
    return DriveError(message, ExitCode.USAGE)


# ---- upload -----------------------------------------------------------------


def _validate_share(share: str | None, role: str) -> None:
    if share == _SHARE_ANYONE and role not in ANYONE_ROLES:
        raise _usage(f"--share anyone allows only {' or '.join(ANYONE_ROLES)}, not {role!r}")


def _plan_row(path: str, args: argparse.Namespace) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise DriveError(f"file not found: {path}", ExitCode.NOT_FOUND)
    return {
        "action": "would-upload",
        "path": path,
        "name": p.name,
        "mime": "(converted)" if args.convert else guess_mime(p),
        "folder": args.folder_id or args.folder or "(root)",
        "convert": args.convert or "",
        "overwrite": args.overwrite,
        "share": f"{args.share}:{args.role}" if args.share else "",
    }


def _share(client: DriveClient, file_id: str, share: str, role: str, notify: bool = True) -> str:
    if share == _SHARE_ANYONE:
        client.share_anyone(file_id, role)
    else:
        client.share_user(file_id, share, role, notify=notify)
    return f"{share}:{role}"


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from None
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def _error_row(path: str, exc: CLIError) -> dict[str, Any]:
    row = dict.fromkeys(_UPLOAD_COLUMNS + _ERROR_COLUMNS, "")
    row.update(action="error", name=Path(path).name, path=path, error=str(exc))
    return row


def _upload_all(client: DriveClient, args: argparse.Namespace, folder_id: str | None) -> int:
    """Upload each path; on a failure keep prior rows, add an error row, and stop."""
    rows: list[dict[str, Any]] = []
    code = 0
    for path in args.paths:
        try:
            result = client.upload(path, folder_id, args.convert, args.overwrite)
        except CLIError as exc:
            rows.append(_error_row(path, exc))
            code = int(exc.code)
            break
        row = {
            "action": result.action,
            "id": result.file.id,
            "name": result.file.name,
            "webViewLink": result.file.web_view_link,
            "shared": "",
        }
        # Record the upload before sharing: if the share fails, the file is
        # already in Drive and its id/link must still be printed.
        rows.append(row)
        if args.share:
            try:
                row["shared"] = _share(
                    client, result.file.id, args.share, args.role, not args.no_notify
                )
            except CLIError as exc:
                rows.append(_error_row(path, exc))
                code = int(exc.code)
                break
    emit_rows(rows, args.format, _UPLOAD_COLUMNS + _ERROR_COLUMNS if code else _UPLOAD_COLUMNS)
    return code


@_command("upload", "Upload files as-is (or --convert to a Google format)", mutating=True)
@app.argument("paths", nargs="+", help="Local files to upload")
@app.argument(
    "--folder",
    help="Folder name (created if missing; sees only app-made folders, else --folder-id)",
)
@app.argument("--folder-id", help="Target folder ID")
@app.argument("--convert", choices=tuple(CONVERT_TARGETS), help="Convert to a Google format")
@app.argument("--share", help="Share after upload: 'anyone' (link) or an email")
@app.argument("--role", choices=ROLES, default=DEFAULT_ROLE, help="Role for --share")
@app.argument("--no-notify", action="store_true", help="With --share EMAIL: skip the email")
@app.argument("--overwrite", action="store_true", help="Update same-name file in folder")
def cmd_upload(args: argparse.Namespace) -> int:
    if args.folder and args.folder_id:
        raise _usage("give only one of --folder or --folder-id")
    _validate_share(args.share, args.role)
    if args.dry_run:
        return emit_rows([_plan_row(p, args) for p in args.paths], args.format, _PLAN_COLUMNS)

    for path in args.paths:  # fail on a missing file before any API call
        if not Path(path).is_file():
            raise DriveError(f"file not found: {path}", ExitCode.NOT_FOUND)
    client = _open_client(args)
    folder_id = args.folder_id
    if args.folder:
        folder_id = client.ensure_folder(args.folder).file.id
    return _upload_all(client, args, folder_id)


# ---- mkdir ------------------------------------------------------------------


@_command("mkdir", "Create a folder (returns the existing one if present)", mutating=True)
@app.argument("name", help="Folder name")
@app.argument("--parent-id", help="Parent folder ID (default: My Drive root)")
def cmd_mkdir(args: argparse.Namespace) -> int:
    if args.dry_run:
        row = {
            "action": "would-ensure-folder",
            "name": args.name,
            "parent": args.parent_id or "(root)",
        }
        return emit_rows([row], args.format)
    result = _open_client(args).ensure_folder(args.name, args.parent_id)
    row = {
        "action": "created" if result.created else "exists",
        "id": result.file.id,
        "name": result.file.name,
        "webViewLink": result.file.web_view_link,
    }
    return emit_rows([row], args.format)


# ---- share ------------------------------------------------------------------


@_command("share", "Share a file/folder by link (--anyone) or with an email", mutating=True)
@app.argument("file_id", help="File or folder ID")
@app.argument("--anyone", action="store_true", help="Anyone with the link can view")
@app.argument("--email", help="Share with this account (Drive sends a notification)")
@app.argument("--no-notify", action="store_true", help="With --email: skip the notification")
@app.argument("--role", choices=ROLES, default=DEFAULT_ROLE, help="Permission role")
def cmd_share(args: argparse.Namespace) -> int:
    if bool(args.anyone) == bool(args.email):
        raise _usage("give exactly one of --anyone or --email")
    target = _SHARE_ANYONE if args.anyone else args.email
    _validate_share(target, args.role)
    if args.dry_run:
        row = {"action": "would-share", "id": args.file_id, "share": target, "role": args.role}
        return emit_rows([row], args.format)
    client = _open_client(args)
    if args.anyone:
        perm = client.share_anyone(args.file_id, args.role)
    else:
        perm = client.share_user(args.file_id, args.email, args.role, notify=not args.no_notify)
    row = {
        "action": "shared",
        "id": perm.file_id,
        "type": perm.type,
        "role": perm.role,
        "email": perm.email,
        "permission_id": perm.permission_id,
    }
    return emit_rows([row], args.format)


# ---- list -------------------------------------------------------------------


@_command("list", "List files (newest first)", mutating=False)
@app.argument("--folder-id", help="Only files in this folder")
@app.argument(
    "--limit", type=_non_negative_int, default=20, help="Max files; 0 = all (default: 20)"
)
def cmd_list(args: argparse.Namespace) -> int:
    files = _open_client(args).list_files(args.folder_id, args.limit)
    rows = [
        {
            "id": f.id,
            "name": f.name,
            "mimeType": f.mime_type,
            "modifiedTime": f.modified_time,
            "webViewLink": f.web_view_link,
        }
        for f in files
    ]
    return emit_rows(
        rows,
        args.format,
        ["id", "name", "mimeType", "modifiedTime", "webViewLink"],
        empty_msg="No files found.",
        structured_empty=True,
    )


# ---- entry point ------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Entry point for the drive CLI."""
    return app.run_with_assistant(
        assistant,
        emit_func=lambda fmt, compact: _lazy_agentic()(fmt, compact),
        argv=argv,
    )


__all__ = ["app", "main"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
