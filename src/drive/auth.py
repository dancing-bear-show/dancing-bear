"""Drive auth: resolve ``[drive.<profile>]`` paths and build a service.

Credentials come from ``~/.config/credentials.ini`` like the other Google
apps, but the token file is separate from Gmail's and carries only the narrow
``drive.file`` scope (files this app creates). Tokens are never printed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from core.cli_errors import AuthError, ConfigError
from core.constants import credential_ini_paths, read_credential_ini_merged

SCOPES = ["https://www.googleapis.com/auth/drive.file"]

_SECTION = "drive"
_CONFIG_DIR = os.path.dirname(credential_ini_paths()[0])
DEFAULT_CREDENTIALS = os.path.join(_CONFIG_DIR, "credentials.json")
DEFAULT_TOKEN = os.path.join(_CONFIG_DIR, "drive_token.json")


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
    creds = credentials or section.get("credentials") or DEFAULT_CREDENTIALS
    tok = token or section.get("token") or DEFAULT_TOKEN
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
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(creds.to_json())


def load_credentials(paths: DrivePaths) -> Any:
    """Load, refresh, or interactively mint credentials for the Drive scope."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise ConfigError(
            "Google API libraries not installed",
            hint="pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib",
        ) from exc

    creds = None
    if os.path.exists(paths.token):
        _check_scope(paths.token)
        creds = Credentials.from_authorized_user_file(paths.token, SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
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


def build_service(paths: DrivePaths) -> Any:
    """Authenticate and return a Drive v3 service."""
    from googleapiclient.discovery import build

    return build("drive", "v3", credentials=load_credentials(paths), cache_discovery=False)
