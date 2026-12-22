"""The ``<pdf>.forms.json`` sidecar: names and hashes only, never values."""

from __future__ import annotations

import json
from dataclasses import dataclass

from core.fileutil import atomic_write_text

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
    # 1-based template pages kept, in output order; None only for a sidecar written before the field.
    template_page_selection: tuple[int, ...] | None = None


def sidecar_path(pdf_path: str) -> str:
    """``<pdf>.forms.json``."""
    return pdf_path + SIDECAR_SUFFIX


def write_sidecar(path: str, sc: Sidecar) -> None:
    """Write ``path`` atomically, owner-only (0o600) like the PDF it describes; refuses a symlink."""
    data = {
        "version": sc.version,
        "form": sc.form,
        "template_sha256": sc.template_sha256,
        "template_pages": sc.template_pages,
        "template_page_selection": (
            None if sc.template_page_selection is None else list(sc.template_page_selection)
        ),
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
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    atomic_write_text(
        path, text, refuse_symlink=True, new_file_mode=0o600, keep_existing_mode=False
    )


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


def _selection(data: dict[str, object], key: str) -> tuple[int, ...] | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(
        isinstance(v, int) and not isinstance(v, bool) for v in value
    ):
        raise ValueError(f"sidecar key {key!r} is not a list of integers")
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
        template_page_selection=_selection(data, "template_page_selection"),
    )
