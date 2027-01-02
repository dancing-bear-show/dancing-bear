"""Receipt sources for ``claims round sweep``: folders, WhatsApp media, Gmail attachments.

Each source yields :class:`Candidate` files received at or after ``since``. All
three are read-only: folders and the WhatsApp store are only read, and Gmail is
searched and attachments downloaded into memory. Nothing here writes a file.
"""

from __future__ import annotations

import argparse
import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from core.cli_errors import UsageError

from .config_types import SweepConfig

FOLDER, WHATSAPP, GMAIL = "folder", "whatsapp", "gmail"
PDF_MAGIC = b"%PDF"
RECEIPT_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".heic")
# Gmail pages of message ids per query (500 ids a page).
GMAIL_MAX_PAGES = 4


@dataclass
class Candidate:
    """One receipt file found by a source; ``data`` holds downloaded bytes (Gmail)."""

    source: str
    origin: str  # folder path, chat name or sender query; recorded in sweep.yaml only
    name: str  # original file name
    received: datetime
    provider: str | None
    path: Path | None = None
    data: bytes | None = field(default=None, repr=False)

    @property
    def suffix(self) -> str:
        return Path(self.name).suffix.lower()

    def read_bytes(self) -> bytes:
        if self.data is not None:
            return self.data
        if self.path is None:  # pragma: no cover - every source sets one
            raise ValueError(f"{self.name}: candidate has no data")
        return self.path.read_bytes()

    def sha256(self) -> str:
        return hashlib.sha256(self.read_bytes()).hexdigest()


def is_receipt_file(name: str, head: bytes) -> bool:
    """A PDF (by suffix and magic bytes) or a common image type."""
    suffix = Path(name).suffix.lower()
    if suffix not in RECEIPT_SUFFIXES:
        return False
    return head.startswith(PDF_MAGIC) if suffix == ".pdf" else True


def _head(path: Path) -> bytes:
    with path.open("rb") as fh:
        return fh.read(len(PDF_MAGIC))


# ------------------------------------------------------------------ folder


def _skip_warning(source: str, path: Path, exc: OSError) -> str:
    """Names the file only: never its contents."""
    return f"{source}: skipped {path.name}: {type(exc).__name__}"


def folder_candidates(
    folder: Path,
    since: datetime,
    sweep: SweepConfig | None,
    warnings: list[str] | None = None,
) -> Iterator[Candidate]:
    """Receipt files directly in ``folder`` with mtime at/after ``since``; unreadable ones warn."""
    if not folder.is_dir():
        raise UsageError(f"--folder is not a directory: {folder}")
    for p in sorted(folder.iterdir()):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            mtime = datetime.fromtimestamp(p.stat().st_mtime)
            if mtime < since or not is_receipt_file(p.name, _head(p)):
                continue
        except OSError as exc:
            if warnings is not None:
                warnings.append(_skip_warning(FOLDER, p, exc))
            continue
        yield Candidate(
            source=FOLDER,
            origin=str(folder),
            name=p.name,
            received=mtime,
            provider=sweep.provider_for_file(p.name) if sweep else None,
            path=p,
        )


# ------------------------------------------------------------------ whatsapp


def _media_name(title: str, path: Path) -> str:
    """The caption as a name only when it carries the media file's own receipt suffix."""
    suffix = Path(title).suffix.lower()
    if suffix in RECEIPT_SUFFIXES and suffix == path.suffix.lower():
        return Path(title).name
    return path.name


def whatsapp_candidates(
    sweep: SweepConfig, since: datetime, warnings: list[str] | None = None
) -> Iterator[Candidate]:
    """Media from each provider's ``whatsapp_chats`` sent at/after ``since``; unreadable ones warn."""
    from whatsapp.search import search_media  # lazy: optional domain

    owner = {c.lower(): p.key for p in sweep.providers.values() for c in p.whatsapp_chats}
    if not owner:
        raise UsageError("--whatsapp: no provider lists whatsapp_chats under sweep.providers")
    db = str(sweep.whatsapp_db) if sweep.whatsapp_db else None
    for row in search_media(owner, since.timestamp(), db_path=db):
        path = Path(row.path)
        name = _media_name(row.title or "", path)
        try:
            if not is_receipt_file(name, _head(path)):
                continue
        except OSError as exc:
            if warnings is not None:
                warnings.append(_skip_warning(WHATSAPP, path, exc))
            continue
        yield Candidate(
            source=WHATSAPP,
            origin=row.partner,
            name=name,
            received=datetime.fromtimestamp(row.unix_ts),
            provider=owner.get(row.partner.lower()),
            path=path,
        )


# ------------------------------------------------------------------ gmail


def gmail_queries(sweep: SweepConfig, since: datetime) -> list[tuple[str, str]]:
    """(provider key, Gmail query) pairs; each query is limited to mail with attachments."""
    tail = f"has:attachment after:{int(since.timestamp())}"
    out = []
    for p in sweep.providers.values():
        if p.gmail_from:
            out.append((p.key, f"from:({' OR '.join(p.gmail_from)}) {tail}"))
        out.extend((p.key, f"({q}) {tail}") for q in p.gmail_query)
    return out


def gmail_client(profile: str) -> Any:
    """An authenticated Gmail provider for a credentials.ini profile."""
    from mail.utils.cli_helpers import gmail_provider_from_args  # lazy: Google APIs

    client = gmail_provider_from_args(
        argparse.Namespace(profile=profile, credentials=None, token=None, cache=None)
    )
    client.authenticate()
    return client


def _message_time(msg: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(msg["internalDate"]) / 1000)
    except (KeyError, TypeError, ValueError):
        return None


def gmail_candidates(
    sweep: SweepConfig,
    since: datetime,
    profile: str,
    client_factory: Callable[[str], Any] | None = None,
) -> Iterator[Candidate]:
    """Attachments on mail matching each provider's gmail_from / gmail_query."""
    queries = gmail_queries(sweep, since)
    if not queries:
        raise UsageError("--gmail-profile: no provider lists gmail_from or gmail_query")
    client = (client_factory or gmail_client)(profile)
    seen: set[str] = set()
    for key, query in queries:
        for mid in client.list_message_ids(query=query, max_pages=GMAIL_MAX_PAGES):
            if mid not in seen:
                seen.add(mid)
                yield from _message_candidates(client, mid, key, query, since)


def _message_candidates(
    client: Any, mid: str, key: str, query: str, since: datetime
) -> Iterator[Candidate]:
    from mail.messages_cli.commands_attachments import list_message_attachments  # lazy

    msg = client.get_message(mid, fmt="full")
    when = _message_time(msg)
    if when is None or when < since:
        return
    for att in list_message_attachments(msg):
        name = Path(att.filename.replace("\\", "/")).name
        if Path(name).suffix.lower() not in RECEIPT_SUFFIXES:
            continue  # never downloaded
        data = client.get_attachment(mid, att.attachment_id)
        if is_receipt_file(name, data[: len(PDF_MAGIC)]):
            yield Candidate(
                source=GMAIL, origin=query, name=name, received=when, provider=key, data=data
            )
