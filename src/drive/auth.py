"""Drive auth: resolve ``[drive.<profile>]`` paths and build a service.

Credentials come from ``~/.config/credentials.ini`` like the other Google
apps, but the token file is separate from Gmail's and carries only the narrow
``drive.file`` scope: files created or opened through this OAuth client
(the ``credentials.json`` app), whichever tool used it. Tokens are never printed.
"""

from __future__ import annotations

import os
import warnings
from dataclasses import dataclass
from typing import Any

from core.cli_errors import AuthError, ConfigError
from core.constants import credential_ini_paths, read_credential_ini_merged

SCOPES = ["https://www.googleapis.com/auth/drive.file"]

_SECTION = "drive"
_INSTALL_HINT = "pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib"
_CREDENTIALS_FILE = "credentials.json"
_TOKEN_FILE = "drive_token.json"  # nosec B105 - file name, not a secret


@dataclass(frozen=True)
class DrivePaths:
    """Resolved locations of the OAuth client file and the Drive token file."""

    credentials: str
    token: str


def resolve_paths(
    profile: str | None = None,
    credentials: str | None = None,
    token: str | None = None,
) -> DrivePaths:
    """Fold explicit args over the ``[drive.<profile>]`` (or ``[drive]``) section, then defaults."""
    ini = read_credential_ini_merged()
    section = ini.get(f"{_SECTION}.{profile}" if profile else _SECTION, {})
    config_dir = os.path.dirname(
        credential_ini_paths()[0]
    )  # resolved per call: honours $CREDENTIALS
    creds = credentials or section.get("credentials") or os.path.join(config_dir, _CREDENTIALS_FILE)
    tok = token or section.get("token") or os.path.join(config_dir, _TOKEN_FILE)
    return DrivePaths(os.path.expanduser(creds), os.path.expanduser(tok))


def _check_scope(token_path: str) -> None:
    """Refuse a token file that lacks the Drive scope (e.g. Gmail's token).

    Re-consenting would overwrite that file, so stop instead.
    """
    from core.fileutil import load_json_object

    recorded = set((load_json_object(token_path) or {}).get("scopes") or [])
    if recorded and not set(SCOPES) <= recorded:
        raise AuthError(
            f"token file {token_path} lacks the Drive scope; use a separate token file",
            hint="Set `token` under [drive.<profile>] in credentials.ini to a new path.",
        )


def _save_token(creds: Any, token_path: str) -> None:
    os.makedirs(os.path.dirname(token_path) or ".", exist_ok=True)
    fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    # open()'s mode only applies when it creates the file; a refresh rewrites an
    # existing token, which would otherwise keep whatever looser mode it had.
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(creds.to_json())


def load_credentials(paths: DrivePaths) -> Any:
    """Load, refresh, or interactively mint credentials for the Drive scope."""
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise ConfigError(
            "Google API libraries not installed",
            hint=_INSTALL_HINT,
        ) from exc

    creds = None
    if os.path.exists(paths.token):
        _check_scope(paths.token)
        creds = Credentials.from_authorized_user_file(paths.token, SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise AuthError(
                f"Drive token refresh failed (expired or revoked): {paths.token}",
                hint=f"Delete {paths.token} and re-run to re-consent.",
            ) from exc
        _save_token(creds, paths.token)
        return creds
    if not os.path.exists(paths.credentials):
        raise ConfigError(
            f"OAuth client file not found: {paths.credentials}",
            hint="Set `credentials` under [drive.<profile>] in ~/.config/credentials.ini.",
        )
    flow = InstalledAppFlow.from_client_secrets_file(paths.credentials, SCOPES)
    creds = flow.run_local_server(port=0)
    _save_token(creds, paths.token)
    return creds


def silence_python_eol_notice() -> None:
    """Hide google.api_core's Python 3.11 end-of-life FutureWarning.

    It prints on every run, and the repo targets 3.11, so in CLI output it is
    noise. Only the module that issues it is matched; any other FutureWarning
    still shows. Called just before the Google imports, so the filter sits
    ahead of anything installed earlier, such as unittest's ``default``.
    """
    warnings.filterwarnings(
        "ignore",
        category=FutureWarning,
        module=r"google\.api_core\._python_version_support",
    )


def build_service(paths: DrivePaths) -> Any:
    """Authenticate and return a Drive v3 service."""
    silence_python_eol_notice()
    try:
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise ConfigError(
            "Google API libraries not installed",
            hint=_INSTALL_HINT,
        ) from exc

    return build("drive", "v3", credentials=load_credentials(paths), cache_discovery=False)
