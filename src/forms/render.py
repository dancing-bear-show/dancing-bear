"""Render field regions to PNG for visual spot-checks.

The PNGs show filled values: treat them like the fill file.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

from .inspect import FieldInfo

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def render_field_png(
    doc: pymupdf.Document, info: FieldInfo, out_path: str, *, margin: float = 6.0, dpi: int = 150
) -> str:
    """page.get_pixmap(clip=rect+margin, dpi=dpi).save(out_path); returns out_path."""
    import pymupdf

    page = doc[info.page - 1]
    x0, y0, x1, y1 = info.rect
    clip = pymupdf.Rect(x0 - margin, y0 - margin, x1 + margin, y1 + margin) & page.rect
    pix = page.get_pixmap(clip=clip, dpi=dpi)
    pix.save(out_path)
    os.chmod(out_path, 0o600)  # the crop shows filled values; keep it owner-only like the fill file
    return out_path


def render_fields(doc: pymupdf.Document, infos: list[FieldInfo], out_dir: str) -> list[str]:
    """One PNG per widget under ``out_dir``, named from the field name and xref."""
    os.makedirs(out_dir, exist_ok=True)
    paths: list[str] = []
    for info in infos:
        stem = _UNSAFE.sub("_", info.name).strip("_") or "field"
        paths.append(render_field_png(doc, info, os.path.join(out_dir, f"{stem}-{info.xref}.png")))
    return paths
