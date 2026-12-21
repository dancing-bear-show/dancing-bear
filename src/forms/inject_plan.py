"""Inject plan: a fill and an ``inject:`` spec resolved into drawing operations.

Planning is pure (spec + fill + font metrics, no document), so build and the POST
readback derive the same expectations from the same inputs. Findings name the
inject entry and enum-word reasons, never a value: a comb overflow reports counts.

Layout rules (PDF points, top-left origin):

* text: one line, ``pad`` from the left edge (or right/centre per ``align``),
  vertically centred, helv shrunk by 0.25 pt from ``font`` to ``min_font``.
* comb: one character per cell, centred in its cell, spaces skipped.
* checkbox / choice: an X inset ``MARK_INSET`` from the rect edges.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass

from .fillfile import FillFile
from .formats import FormatError, parse_bool
from .report import Report
from .spec_model import FormSpec, InjectSpec, Rect, did_you_mean
from .textmetrics import text_width

MARK_INSET = 1.6
MARK_WIDTH = 1.3
MIN_MARK_SIZE = 2 * MARK_INSET + 0.8
SHRINK_STEP = 0.25
BASELINE_FACTOR = 0.36  # baseline sits this many font sizes below the vertical centre
HELV_ASCENT = 0.718  # Helvetica AFM ascender, in font sizes
HELV_DESCENT = 0.207  # Helvetica AFM descender, in font sizes


@dataclass(frozen=True)
class Glyphs:
    """One string to draw with its baseline-left origin."""

    text: str
    x: float
    y: float


@dataclass(frozen=True)
class Overlay:
    """Everything drawn (and expected back) for one inject entry. ``text`` fields hold fill values."""

    key: str
    page: int
    font: float = 0.0
    glyphs: tuple[Glyphs, ...] = ()
    marks: tuple[Rect, ...] = ()
    text_probes: tuple[tuple[Rect, str], ...] = ()
    mark_probes: tuple[tuple[Rect, bool], ...] = ()


def _blank(raw: object) -> bool:
    return raw is None or (isinstance(raw, str) and raw.strip() == "")


def _baseline(y0: float, y1: float, font: float) -> float:
    return y0 + (y1 - y0) / 2 + font * BASELINE_FACTOR


def _printable(text: str, charset: str) -> bool:
    """Spaces are always allowed (they skip a cell); other characters must fit ``charset``."""
    body = text.replace(" ", "")
    if not (body.isascii() and body.isprintable()):
        return False
    if charset == "digits":
        return body.isdigit()
    if charset == "alnum":
        return body.isalnum()
    return True


def _vertical_limit(y0: float, y1: float) -> float:
    """Largest font size whose helv ascent and descent stay inside ``y0``..``y1`` at the planned baseline."""
    half = (y1 - y0) / 2
    reach = max(HELV_ASCENT - BASELINE_FACTOR, BASELINE_FACTOR + HELV_DESCENT)
    return half / reach if half > 0 else 0.0


def _fits(text: str, size: float, avail: float, limit: float) -> bool:
    return size <= limit + 1e-9 and text_width(text, size) <= avail


def _fit_font(text: str, entry: InjectSpec, width: float, limit: float) -> float | None:
    """Largest size from ``font`` down to ``min_font`` (0.25 pt steps) at which ``text`` fits, else None.

    Width is linear in size, so the first fitting step is computed directly rather than looped
    to, and the minimum is always tried as the final endpoint.
    """
    avail = width - 2 * entry.pad
    if _fits(text, entry.font, avail, limit):
        return entry.font
    unit = text_width(text, 1.0)
    cap = min(limit, avail / unit if unit > 0 else limit)
    steps = math.ceil((entry.font - cap) / SHRINK_STEP - 1e-9) if cap > 0 else 0
    stepped = entry.font - max(steps, 0) * SHRINK_STEP
    for size in (stepped, entry.min_font):
        if entry.min_font - 1e-9 <= size <= entry.font and _fits(text, size, avail, limit):
            return size
    return None


def _plan_text(report: Report, entry: InjectSpec, text: str) -> Overlay | None:
    x0, y0, x1, y1 = entry.rect or (0.0, 0.0, 0.0, 0.0)
    if any(unicodedata.category(c) == "Cc" for c in text):
        report.add("error", "E_BAD_VALUE", entry.name, kind="text", reason="format")
        return None
    try:
        text.encode("latin-1")
    except UnicodeEncodeError:
        report.add("error", "E_BAD_VALUE", entry.name, kind="text", reason="charset")
        return None
    limit = _vertical_limit(y0, y1)
    size = _fit_font(text, entry, x1 - x0, limit)
    if size is None and entry.min_font > limit + 1e-9:
        reason = f"box {round(y1 - y0, 1)} pt tall is too short for min font {entry.min_font}"
        report.add("error", "E_BAD_VALUE", entry.name, kind="text", reason=reason)
        return None
    if size is None:
        report.add("error", "E_TRUNCATED", entry.name, width=round(x1 - x0, 1), font=entry.min_font)
        return None
    span = text_width(text, size)
    left = {"left": x0 + entry.pad, "right": x1 - entry.pad - span}.get(
        entry.align, x0 + (x1 - x0 - span) / 2
    )
    return Overlay(
        entry.name,
        entry.page,
        size,
        glyphs=(Glyphs(text, left, _baseline(y0, y1, size)),),
        text_probes=(((x0, y0, x1, y1), text),),
    )


def _plan_comb(report: Report, entry: InjectSpec, text: str) -> Overlay | None:
    if not _printable(text, entry.charset):
        report.add("error", "E_BAD_VALUE", entry.name, kind="comb", reason="charset")
        return None
    if len(text) > entry.cells:
        reason = f"length {len(text)} exceeds {entry.cells} cells"
        report.add("error", "E_BAD_VALUE", entry.name, kind="comb", reason=reason)
        return None
    cells = text.rjust(entry.cells) if entry.align == "right" else text.ljust(entry.cells)
    if entry.font > _vertical_limit(entry.y0, entry.y1) + 1e-9:
        reason = f"cell {round(entry.y1 - entry.y0, 1)} pt tall is too short for font {entry.font}"
        report.add("error", "E_BAD_VALUE", entry.name, kind="comb", reason=reason)
        return None
    base = _baseline(entry.y0, entry.y1, entry.font)
    glyphs: list[Glyphs] = []
    for i, ch in enumerate(cells):
        if ch == " ":
            continue
        span = text_width(ch, entry.font)
        if span > entry.cell_width:
            report.add(
                "error",
                "E_TRUNCATED",
                entry.name,
                width=round(entry.cell_width, 1),
                font=entry.font,
            )
            return None
        glyphs.append(
            Glyphs(ch, entry.x + i * entry.cell_width + (entry.cell_width - span) / 2, base)
        )
    probes = tuple((rect, cells[i].strip()) for i, rect in enumerate(entry.rects().values()))
    return Overlay(entry.name, entry.page, entry.font, tuple(glyphs), text_probes=probes)


def _plan_checkbox(report: Report, entry: InjectSpec, raw: str) -> Overlay | None:
    try:
        ticked = parse_bool(raw)
    except FormatError as exc:
        report.add("error", "E_BAD_VALUE", entry.name, kind="checkbox", reason=exc.reason)
        return None
    rect = entry.rect or (0.0, 0.0, 0.0, 0.0)
    return Overlay(
        entry.name, entry.page, marks=(rect,) if ticked else (), mark_probes=((rect, ticked),)
    )


def _plan_choice(report: Report, entry: InjectSpec, raw: str) -> Overlay | None:
    options = entry.options or {}
    key = raw.strip()
    if key not in options:
        reason = f"option, closest {did_you_mean(key, list(options))}"
        report.add("error", "E_BAD_VALUE", entry.name, kind="choice", reason=reason)
        return None
    return Overlay(
        entry.name,
        entry.page,
        marks=(options[key],),
        mark_probes=tuple((rect, name == key) for name, rect in options.items()),
    )


def _empty(entry: InjectSpec) -> Overlay:
    """The overlay of an entry with no value: nothing drawn, nothing expected in its regions."""
    if entry.kind == "choice":
        return Overlay(
            entry.name,
            entry.page,
            mark_probes=tuple((r, False) for r in (entry.options or {}).values()),
        )
    if entry.kind == "checkbox":
        return Overlay(entry.name, entry.page, mark_probes=((entry.rect or (0, 0, 0, 0), False),))
    return Overlay(
        entry.name, entry.page, text_probes=tuple((r, "") for r in entry.rects().values())
    )


def _plan_entry(report: Report, entry: InjectSpec, raw: object) -> Overlay | None:
    if _blank(raw):
        if entry.required:
            report.add("error", "E_MISSING_REQUIRED", entry.name)
            return None
        return _empty(entry)
    if not isinstance(raw, str):
        report.add("error", "E_BAD_VALUE", entry.name, kind=entry.kind, reason="not_scalar")
        return None
    if entry.kind == "text":
        return _plan_text(report, entry, raw.strip())
    if entry.kind == "comb":
        return _plan_comb(report, entry, raw.strip())
    if entry.kind == "checkbox":
        return _plan_checkbox(report, entry, raw)
    return _plan_choice(report, entry, raw)


def plan_overlays(spec: FormSpec, fill: FillFile, report: Report) -> list[Overlay]:
    """Overlays for every inject entry; value problems are added to ``report`` (entry omitted)."""
    plans = (
        _plan_entry(report, entry, fill.values.get(name)) for name, entry in spec.inject.items()
    )
    return [plan for plan in plans if plan is not None]
