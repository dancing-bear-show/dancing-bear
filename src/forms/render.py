"""Render field regions to PNG for visual spot-checks.

The PNGs show filled values: treat them like the fill file.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

from .inspect import FieldInfo
from .perms import PRIVATE_DIR, owner_only

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _render_png(
    doc: pymupdf.Document,
    page_no: int,
    rect: tuple[float, float, float, float],
    out_path: str,
    *,
    margin: float = 6.0,
    dpi: int = 150,
) -> str:
    """page.get_pixmap(clip=rect+margin, dpi=dpi).save(out_path); returns out_path."""
    import pymupdf

    page = doc[page_no]
    x0, y0, x1, y1 = rect
    clip = pymupdf.Rect(x0 - margin, y0 - margin, x1 + margin, y1 + margin) & page.rect
    pix = page.get_pixmap(clip=clip, dpi=dpi)
    # The crop shows filled values: never create it wider than owner-only, and
    # replace (not truncate) a stale PNG, which would keep its old mode.
    if os.path.lexists(out_path):
        os.remove(out_path)
    with owner_only():
        pix.save(out_path)
    return out_path


def render_field_png(
    doc: pymupdf.Document, info: FieldInfo, out_path: str, *, margin: float = 6.0, dpi: int = 150
) -> str:
    """PNG of one widget's rect (+ margin) to ``out_path``; returns it."""
    return _render_png(doc, info.page - 1, info.rect, out_path, margin=margin, dpi=dpi)


def render_regions(
    doc: pymupdf.Document,
    regions: list[tuple[str, int, tuple[float, float, float, float]]],
    out_dir: str,
) -> list[str]:
    """One PNG per (name, 0-based page, rect) under ``out_dir``, named from the entry name."""
    os.makedirs(out_dir, mode=PRIVATE_DIR, exist_ok=True)
    paths: list[str] = []
    used: set[str] = set()
    for name, page_no, rect in regions:
        stem = _UNSAFE.sub("_", name).strip("_") or "region"
        unique, n = stem, 1
        # distinct names can sanitize to one stem, or differ only in case
        # (one file on a case-insensitive filesystem)
        while unique.casefold() in used:
            n += 1
            unique = f"{stem}-{n}"
        used.add(unique.casefold())
        paths.append(_render_png(doc, page_no, rect, os.path.join(out_dir, f"{unique}.png")))
    return paths


def render_fields(doc: pymupdf.Document, infos: list[FieldInfo], out_dir: str) -> list[str]:
    """One PNG per widget under ``out_dir``, named from the field name and xref."""
    os.makedirs(out_dir, mode=PRIVATE_DIR, exist_ok=True)
    paths: list[str] = []
    for info in infos:
        stem = _UNSAFE.sub("_", info.name).strip("_") or "field"
        paths.append(render_field_png(doc, info, os.path.join(out_dir, f"{stem}-{info.xref}.png")))
    return paths
