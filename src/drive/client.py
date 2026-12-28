"""Thin Drive v3 client: upload, folders, name lookup, listing, sharing.

The client wraps an already-built ``files``/``permissions`` service object, so
it never imports Google libraries at module load and tests can pass a fake.
"""

from __future__ import annotations

import mimetypes
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.cli_errors import CLIError, ExitCode

MIME_FOLDER = "application/vnd.google-apps.folder"

# --convert target -> Google-native MIME type.
CONVERT_TARGETS: dict[str, str] = {
    "docs": "application/vnd.google-apps.document",
    "sheets": "application/vnd.google-apps.spreadsheet",
    "slides": "application/vnd.google-apps.presentation",
}

# Extensions whose MIME type must not depend on the host's mimetypes database.
_KNOWN_MIMES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".ppt": "application/vnd.ms-powerpoint",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".md": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}

ROLES = ("reader", "commenter", "writer")
DEFAULT_ROLE = "reader"
# A link anyone can open must never be an edit link.
ANYONE_ROLES = ("reader", "commenter")

FILE_FIELDS = "id, name, mimeType, webViewLink, modifiedTime"
_LIST_FIELDS = f"nextPageToken, files({FILE_FIELDS}, parents)"
_MAX_PAGE_SIZE = 100

MediaFactory = Callable[[str, str], Any]


class DriveError(CLIError):
    """A Drive API call failed or the request was invalid."""

    def __init__(self, message: str, code: ExitCode = ExitCode.ERROR) -> None:
        super().__init__(message, code)


@dataclass(frozen=True)
class DriveFile:
    """The subset of Drive file metadata this CLI reports."""

    id: str
    name: str
    mime_type: str
    web_view_link: str
    modified_time: str = ""

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> DriveFile:
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            mime_type=str(data.get("mimeType", "")),
            web_view_link=str(data.get("webViewLink", "")),
            modified_time=str(data.get("modifiedTime", "")),
        )


@dataclass(frozen=True)
class UploadResult:
    """Outcome of one upload: the file and whether it was created or updated."""

    file: DriveFile
    action: str  # "created" | "updated"


@dataclass(frozen=True)
class FolderResult:
    """Outcome of an idempotent folder create."""

    file: DriveFile
    created: bool


@dataclass(frozen=True)
class PermissionResult:
    """A permission granted on a file."""

    file_id: str
    permission_id: str
    type: str  # "anyone" | "user"
    role: str
    email: str = ""


def _quote(value: str) -> str:
    """Escape a value for use inside a single-quoted Drive query string."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def guess_mime(path: Path) -> str:
    """MIME type for the raw bytes of ``path`` (never a Google-native type)."""
    ext = path.suffix.lower()
    if ext in _KNOWN_MIMES:
        return _KNOWN_MIMES[ext]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _default_media(path: str, mime_type: str) -> Any:
    from googleapiclient.http import MediaFileUpload

    return MediaFileUpload(path, mimetype=mime_type, resumable=True)


def _execute(request: Any, action: str) -> Any:
    """Run an API request, turning Google client errors into DriveError."""
    try:
        return request.execute()
    except Exception as exc:
        if type(exc).__module__.startswith(("googleapiclient", "google.auth")):
            raise DriveError(f"{action} failed: {exc}") from exc
        raise


class DriveClient:
    """Drive operations over an injected ``googleapiclient`` service."""

    def __init__(self, service: Any, media_factory: MediaFactory | None = None) -> None:
        self._service = service
        self._media = media_factory or _default_media

    # ---- lookup ------------------------------------------------------------

    def find_by_name(
        self,
        name: str,
        parent_id: str | None = None,
        mime_type: str | None = None,
    ) -> list[DriveFile]:
        """Files you own with exactly this name, newest first.

        Without ``mime_type``, folders are excluded. ``parent_id`` defaults to
        My Drive root so same-named files in other folders never match.
        """
        parts = [
            f"name='{_quote(name)}'",
            "trashed=false",
            "'me' in owners",
            f"'{_quote(parent_id or 'root')}' in parents",
        ]
        parts.append(f"mimeType='{mime_type}'" if mime_type else f"mimeType!='{MIME_FOLDER}'")
        resp = _execute(
            self._service.files().list(
                q=" and ".join(parts),
                fields=_LIST_FIELDS,
                orderBy="modifiedTime desc",
            ),
            f"find '{name}'",
        )
        return [DriveFile.from_api(f) for f in resp.get("files", [])]

    def list_files(self, folder_id: str | None = None, limit: int = 20) -> list[DriveFile]:
        """Non-trashed files, newest first; ``limit`` 0 means all pages."""
        if limit < 0:
            raise DriveError("limit must be >= 0", ExitCode.USAGE)
        query = "trashed=false"
        if folder_id:
            query += f" and '{_quote(folder_id)}' in parents"
        files: list[DriveFile] = []
        page_token: str | None = None
        while True:
            page_size = _MAX_PAGE_SIZE if limit == 0 else min(limit - len(files), _MAX_PAGE_SIZE)
            resp = _execute(
                self._service.files().list(
                    q=query,
                    pageSize=page_size,
                    fields=_LIST_FIELDS,
                    orderBy="modifiedTime desc",
                    pageToken=page_token,
                ),
                "list files",
            )
            files.extend(DriveFile.from_api(f) for f in resp.get("files", []))
            page_token = resp.get("nextPageToken")
            if not page_token or (limit and len(files) >= limit):
                break
        return files[:limit] if limit else files

    # ---- folders -----------------------------------------------------------

    def ensure_folder(self, name: str, parent_id: str | None = None) -> FolderResult:
        """Return the folder called ``name`` under ``parent_id``, creating it if absent."""
        existing = self.find_by_name(name, parent_id, mime_type=MIME_FOLDER)
        if existing:
            return FolderResult(existing[0], created=False)
        body: dict[str, Any] = {"name": name, "mimeType": MIME_FOLDER}
        if parent_id:
            body["parents"] = [parent_id]
        data = _execute(
            self._service.files().create(body=body, fields=FILE_FIELDS),
            f"create folder '{name}'",
        )
        return FolderResult(DriveFile.from_api(data), created=True)

    # ---- upload ------------------------------------------------------------

    def upload(
        self,
        local_path: str,
        folder_id: str | None = None,
        convert: str | None = None,
        overwrite: bool = False,
        *,
        update_file_id: str | None = None,
    ) -> UploadResult:
        """Upload a file as-is, or converted to a Google format when ``convert`` is set.

        With ``overwrite``, the newest same-name file in the target folder is
        updated in place (same id and link) instead of creating a duplicate.
        With ``update_file_id``, that exact file is updated after its MIME type
        is verified; it cannot combine with ``overwrite`` or ``folder_id``.
        """
        path = Path(local_path)
        if not path.is_file():
            raise DriveError(f"file not found: {local_path}", ExitCode.NOT_FOUND)
        google_mime = self._convert_mime(convert)
        local_mime = guess_mime(path)
        if update_file_id is not None:
            if not update_file_id.strip():
                raise DriveError("update_file_id must not be empty", ExitCode.USAGE)
            if overwrite or folder_id is not None:
                raise DriveError(
                    "update_file_id cannot combine with overwrite or folder_id", ExitCode.USAGE
                )
            expected = frozenset({google_mime or local_mime, local_mime})
            media = self._media(str(path), local_mime)
            return self._update_by_id(path, media, update_file_id, expected)
        media = self._media(str(path), local_mime)

        if overwrite:
            # Pin to the exact MIME so a same-named Google-native file is never overwritten.
            matches = self.find_by_name(
                path.name, folder_id, mime_type=google_mime or guess_mime(path)
            )
            if matches:
                data = _execute(
                    self._service.files().update(
                        fileId=matches[0].id, media_body=media, fields=FILE_FIELDS
                    ),
                    f"update '{path.name}'",
                )
                return UploadResult(DriveFile.from_api(data), "updated")

        body: dict[str, Any] = {"name": path.name}
        if google_mime:
            body["mimeType"] = google_mime
        if folder_id:
            body["parents"] = [folder_id]
        data = _execute(
            self._service.files().create(body=body, media_body=media, fields=FILE_FIELDS),
            f"upload '{path.name}'",
        )
        return UploadResult(DriveFile.from_api(data), "created")

    def _update_by_id(
        self, path: Path, media: Any, file_id: str, expected_mimes: frozenset[str]
    ) -> UploadResult:
        """Update ``file_id`` in place after checking its MIME type matches."""
        current = _execute(
            self._service.files().get(fileId=file_id, fields=FILE_FIELDS),
            f"get {file_id}",
        )
        actual = current.get("mimeType") or ""
        if actual not in expected_mimes:
            raise DriveError(
                f"{file_id} is {actual or 'unknown type'}; expected one of: "
                f"{', '.join(sorted(expected_mimes))}",
                ExitCode.USAGE,
            )
        data = _execute(
            self._service.files().update(fileId=file_id, media_body=media, fields=FILE_FIELDS),
            f"update '{path.name}'",
        )
        return UploadResult(DriveFile.from_api(data), "updated")

    @staticmethod
    def _convert_mime(convert: str | None) -> str | None:
        if convert is None:
            return None
        if convert not in CONVERT_TARGETS:
            raise DriveError(
                f"invalid --convert {convert!r}; one of: {', '.join(CONVERT_TARGETS)}",
                ExitCode.USAGE,
            )
        return CONVERT_TARGETS[convert]

    # ---- sharing -----------------------------------------------------------

    def share_anyone(self, file_id: str, role: str = DEFAULT_ROLE) -> PermissionResult:
        """Grant link access to anyone (no sign-in); read-only by default."""
        if role not in ANYONE_ROLES:
            raise DriveError(
                f"--anyone allows only {' or '.join(ANYONE_ROLES)}, not {role!r}",
                ExitCode.USAGE,
            )
        return self._create_permission(file_id, {"type": "anyone", "role": role}, notify=None)

    def share_user(
        self, file_id: str, email: str, role: str = DEFAULT_ROLE, notify: bool = True
    ) -> PermissionResult:
        """Share with one account; Drive emails them unless ``notify`` is False."""
        if role not in ROLES:
            raise DriveError(f"invalid role {role!r}; one of: {', '.join(ROLES)}", ExitCode.USAGE)
        body = {"type": "user", "role": role, "emailAddress": email}
        return self._create_permission(file_id, body, notify=notify)

    def _create_permission(
        self, file_id: str, body: dict[str, str], notify: bool | None
    ) -> PermissionResult:
        kwargs: dict[str, Any] = {"fileId": file_id, "body": body, "fields": "id, type, role"}
        if notify is not None:
            kwargs["sendNotificationEmail"] = notify
        data = _execute(self._service.permissions().create(**kwargs), f"share {file_id}")
        return PermissionResult(
            file_id=file_id,
            permission_id=str(data.get("id", "")),
            type=body["type"],
            role=body["role"],
            email=body.get("emailAddress", ""),
        )

    def list_permissions(self, file_id: str) -> list[dict[str, Any]]:
        """Permissions on a file: id, type, role, emailAddress."""
        resp = _execute(
            self._service.permissions().list(
                fileId=file_id, fields="permissions(id, type, role, emailAddress)"
            ),
            f"list permissions for {file_id}",
        )
        perms: list[dict[str, Any]] = resp.get("permissions", [])
        return perms
