"""Append attachment PDFs and hash their pages for order verification.

Attachments are identified by 1-based index and sha256 only, never by name or
path. A page hash covers the decoded content stream and every XObject the
page references, so two image-only scans of the same size hash differently.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

_REF = re.compile(r"/([^\s/<>\[\]()]+)\s+(\d+)\s+0\s+R")


@dataclass(frozen=True)
class AttachmentRecord:
    index: int
    sha256: str
    pages: int
    page_sha256: tuple[str, ...]


def file_sha256(path: str) -> str:
    """Hex sha256 of a file's bytes."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _xobject_refs(doc: pymupdf.Document, xref: int) -> list[tuple[str, int]]:
    """(resource name, xref) of the /Resources /XObject dict of ``xref``."""
    kind, value = doc.xref_get_key(xref, "Resources/XObject")
    owner = xref
    # Page /Resources is inheritable from the page tree.
    while kind == "null" and doc.xref_get_key(owner, "Resources")[0] == "null":
        parent_kind, parent = doc.xref_get_key(owner, "Parent")
        if parent_kind != "xref":
            break
        owner = int(parent.split()[0])
        kind, value = doc.xref_get_key(owner, "Resources/XObject")
    if kind == "xref":
        value = doc.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "dict":
        return []
    return sorted((name, int(num)) for name, num in _REF.findall(value))


def _hash_xobjects(
    doc: pymupdf.Document, xref: int, update: Callable[[bytes], None], seen: set[int]
) -> None:
    for name, ref in _xobject_refs(doc, xref):
        update(b"/" + name.encode("latin-1", "replace"))
        if ref in seen:
            continue
        seen.add(ref)
        update(doc.xref_stream(ref) or b"")
        if doc.xref_get_key(ref, "Subtype")[1] == "/Form":
            _hash_xobjects(doc, ref, update, seen)


def page_hash(page: pymupdf.Page) -> str:
    """sha256 over the decoded content stream, then every referenced XObject stream."""
    digest = hashlib.sha256()
    digest.update(page.read_contents())
    _hash_xobjects(page.parent, page.xref, digest.update, set())
    return digest.hexdigest()


def expected_records(paths: list[str]) -> list[AttachmentRecord]:
    """Records recomputed from the attachment files, in order."""
    import pymupdf

    records: list[AttachmentRecord] = []
    for index, path in enumerate(paths, start=1):
        with pymupdf.open(path, filetype="pdf") as src:
            hashes = tuple(page_hash(src[p]) for p in range(src.page_count))
        records.append(AttachmentRecord(index, file_sha256(path), len(hashes), hashes))
    return records


def append_attachments(doc: pymupdf.Document, paths: list[str]) -> list[AttachmentRecord]:
    """insert_pdf each attachment in order; records come from the files."""
    import pymupdf

    for path in paths:
        with pymupdf.open(path, filetype="pdf") as src:
            doc.insert_pdf(src)
    return expected_records(paths)
