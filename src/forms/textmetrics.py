"""Helvetica text metrics shared by preflight, build fit gates and inject planning."""

from __future__ import annotations

FONT = "helv"


def text_width(text: str, font_size: float) -> float:
    """Helv width of ``text`` at ``font_size`` (padding is the caller's)."""
    import pymupdf

    return float(pymupdf.get_text_length(text, fontname=FONT, fontsize=font_size))
