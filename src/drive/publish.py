"""Upload a generated file to Drive; shared by the slides/sheets/diagrams CLIs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from core.cli_errors import CLIError, ExitCode
from core.publish_args import PublishOptions

from .client import DriveClient, UploadResult, guess_mime


def open_client(profile: str | None = None) -> DriveClient:
    """Authenticate and build the client. Lazy so --help and dry runs need no Google libs."""
    from .auth import build_service, resolve_paths

    return DriveClient(build_service(resolve_paths(profile)))


def publish_file(
    path: str,
    convert: str | None,
    options: PublishOptions,
    client: DriveClient | None = None,
) -> UploadResult:
    """Upload ``path``; option conflicts are validated by the caller and the client."""
    drive = client if client is not None else open_client(options.profile)
    return drive.upload(path, options.folder_id, convert, update_file_id=options.update_file_id)


def _plan_line(path: str, convert: str | None, options: PublishOptions) -> str:
    p = Path(path)
    mime = "(converted)" if convert else guess_mime(p)
    line = (
        f"would-upload path={path} name={p.name} mime={mime} "
        f"folder={'(root)' if options.folder_id is None else options.folder_id} convert={convert or ''} overwrite=false"
    )
    if options.update_file_id is not None:
        line += f" update={options.update_file_id}"
    return line


def _transport_errors() -> tuple[type[BaseException], ...]:
    try:
        import httplib2
    except ImportError:
        return (OSError,)
    return (OSError, httplib2.HttpLib2Error)


def _exit_code(exc: CLIError) -> int:
    code = int(exc.code)
    return int(ExitCode.NETWORK_ERROR) if code == int(ExitCode.ERROR) else code


def _upload_and_report(
    path: str, convert: str | None, options: PublishOptions, client: DriveClient | None
) -> int:
    try:
        result = publish_file(path, convert, options, client)
    except CLIError as exc:
        print(f"Error publishing: {exc}", file=sys.stderr)
        return _exit_code(exc)
    except _transport_errors() as exc:
        print(f"Error publishing: {exc}", file=sys.stderr)
        return int(ExitCode.NETWORK_ERROR)
    print(f"Published: {result.action} {result.file.id} {result.file.web_view_link}")
    return 0


def publish_generated(
    path: str,
    convert: str | None,
    args: argparse.Namespace,
    client: DriveClient | None = None,
) -> int:
    """Publish a generated file: 0 on success, 5 if the upload fails, else the CLIError code."""
    options = PublishOptions.from_args(args)
    if options.dry_run:
        print(_plan_line(path, convert, options))
        return 0
    return _upload_and_report(path, convert, options, client)
