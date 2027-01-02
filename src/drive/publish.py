"""Upload a generated file to Drive; shared by the slides/sheets/diagrams CLIs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from core.cli_errors import CLIError, ConfigError, ExitCode
from core.publish_args import PublishOptions

from .client import DriveClient, UploadResult, guess_mime


def open_client(profile: str | None = None) -> DriveClient:
    """Authenticate and build the client. Lazy so --help and dry runs need no Google libs."""
    from .auth import build_service, resolve_paths

    return DriveClient(build_service(resolve_paths(profile)))


# --convert target -> suffix the generator writes for it.
_EXPECTED_SUFFIX = {"slides": ".pptx", "sheets": ".xlsx"}


def _require_profile(profile: str) -> None:
    """Reject an explicit profile with no ``[drive.<profile>]`` keys, so a typo cannot use default credentials."""
    from core.constants import read_credential_ini_merged

    if not read_credential_ini_merged().get(f"drive.{profile}"):
        raise ConfigError(
            f"no [drive.{profile}] section in the credentials file",
            hint="Check the --profile name or add the section with `credentials` and `token`.",
        )


def _check_suffix(path: str, convert: str | None) -> None:
    expected = _EXPECTED_SUFFIX.get(convert or "")
    if expected is not None and Path(path).suffix.lower() != expected:
        raise CLIError(
            f"--publish with {convert} output needs a {expected} file, got {Path(path).name!r}",
            ExitCode.USAGE,
        )


def publish_file(
    path: str,
    convert: str | None,
    options: PublishOptions,
    client: DriveClient | None = None,
) -> UploadResult:
    """Upload ``path``; option conflicts are validated by the caller and the client."""
    if client is None:
        if options.profile is not None:
            _require_profile(options.profile)
        client = open_client(options.profile)
    drive = client
    return drive.upload(path, options.folder_id, convert, update_file_id=options.update_file_id)


def _plan_line(path: str, convert: str | None, options: PublishOptions) -> str:
    p = Path(path)
    mime = "(converted)" if convert else guess_mime(p)
    if options.update_file_id is not None:
        return (
            f"would-update path={path} name={p.name} mime={mime} "
            f"folder=(unchanged) convert={convert or ''} update={options.update_file_id}"
        )
    return (
        f"would-upload path={path} name={p.name} mime={mime} "
        f"folder={'(root)' if options.folder_id is None else options.folder_id} convert={convert or ''} overwrite=false"
    )


def _transport_errors() -> tuple[type[BaseException], ...]:
    errors: tuple[type[BaseException], ...] = (OSError,)
    try:
        import httplib2

        errors += (httplib2.HttpLib2Error,)
    except ImportError:
        # Optional dependency: without httplib2 its errors cannot occur.
        pass
    try:
        from google.auth.exceptions import TransportError

        errors += (TransportError,)
    except ImportError:
        # Optional dependency: without google-auth its errors cannot occur.
        pass
    return errors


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
        if exc.hint:
            print(f"Hint: {exc.hint}", file=sys.stderr)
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
    try:
        _check_suffix(path, convert)
    except CLIError as exc:
        print(f"Error publishing: {exc}", file=sys.stderr)
        return _exit_code(exc)
    if options.dry_run:
        print(_plan_line(path, convert, options))
        return 0
    return _upload_and_report(path, convert, options, client)
