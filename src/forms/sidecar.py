"""The ``<pdf>.forms.json`` sidecar: names and hashes only, never values."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

from .attachments import AttachmentRecord

SIDECAR_SUFFIX = ".forms.json"
SIDECAR_VERSION = 1


@dataclass(frozen=True)
class Sidecar:
    version: int
    form: str
    template_sha256: str
    template_pages: int
    pdf_sha256: str
    flattened: bool
    fields_written: tuple[str, ...]
    attachments: tuple[AttachmentRecord, ...]


def sidecar_path(pdf_path: str) -> str:
    """``<pdf>.forms.json``."""
    return pdf_path + SIDECAR_SUFFIX


def write_sidecar(path: str, sc: Sidecar) -> None:
    """Write exactly ``path``, owner-only (0o600) like the PDF it describes."""
    data = {
        "version": sc.version,
        "form": sc.form,
        "template_sha256": sc.template_sha256,
        "template_pages": sc.template_pages,
        "pdf_sha256": sc.pdf_sha256,
        "flattened": sc.flattened,
        "fields_written": list(sc.fields_written),
        "attachments": [
            {
                "index": a.index,
                "sha256": a.sha256,
                "pages": a.pages,
                "page_sha256": list(a.page_sha256),
            }
            for a in sc.attachments
        ],
    }
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)  # an existing file keeps its mode through O_TRUNC; owner-only regardless
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")


def _int(data: dict[str, object], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"sidecar key {key!r} is not an integer")
    return value


def _str(data: dict[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(f"sidecar key {key!r} is not a string")
    return value


def _strs(data: dict[str, object], key: str) -> tuple[str, ...]:
    value = data.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"sidecar key {key!r} is not a list of strings")
    return tuple(value)


def _record(raw: object) -> AttachmentRecord:
    if not isinstance(raw, dict):
        raise ValueError("sidecar attachment record is not an object")
    return AttachmentRecord(
        index=_int(raw, "index"),
        sha256=_str(raw, "sha256"),
        pages=_int(raw, "pages"),
        page_sha256=_strs(raw, "page_sha256"),
    )


def read_sidecar(path: str) -> Sidecar:
    """Parse a sidecar; FileNotFoundError when absent, ValueError when malformed."""
    with open(path, encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError:
            raise ValueError("sidecar is not valid JSON") from None
    if not isinstance(data, dict):
        raise ValueError("sidecar is not an object")
    flattened = data.get("flattened")
    attachments = data.get("attachments")
    if not isinstance(flattened, bool) or not isinstance(attachments, list):
        raise ValueError("sidecar flattened/attachments mistyped")
    return Sidecar(
        version=_int(data, "version"),
        form=_str(data, "form"),
        template_sha256=_str(data, "template_sha256"),
        template_pages=_int(data, "template_pages"),
        pdf_sha256=_str(data, "pdf_sha256"),
        flattened=flattened,
        fields_written=_strs(data, "fields_written"),
        attachments=tuple(_record(a) for a in attachments),
    )
