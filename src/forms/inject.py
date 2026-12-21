"""Draw inject overlays, check their targets against the template, and read them back.

Coordinates are PDF points, top-left origin, in the template's own page numbers
(``InjectSpec.page``); ``FormSpec.pages`` then selects and orders the output pages.
Readback compares what each region of the output carries against what the
plan expects: extracted text per rect or comb cell, and X-mark line segments
per checkbox rect (output minus template, so printed boxes do not count).
Findings name the entry only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .inject_plan import MARK_INSET, MARK_WIDTH, MIN_MARK_SIZE, Overlay
from .report import Report
from .spec_model import FormSpec, InjectSpec, Rect
from .textmetrics import FONT

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

BLACK = (0.0, 0.0, 0.0)
_EDGE = 0.01  # tolerance for "inside the page" and "inside the rect", pt
_BORDER = 0.5  # how far from a rect edge a stroke still counts as the printed border, pt
_MARK_LINES = 2  # an X is two segments


# ------------------------------------------------------------------ drawing


def _draw_x(page: pymupdf.Page, rect: Rect) -> None:
    x0, y0, x1, y1 = rect
    for a, b in (
        ((x0 + MARK_INSET, y0 + MARK_INSET), (x1 - MARK_INSET, y1 - MARK_INSET)),
        ((x0 + MARK_INSET, y1 - MARK_INSET), (x1 - MARK_INSET, y0 + MARK_INSET)),
    ):
        page.draw_line(a, b, color=BLACK, width=MARK_WIDTH)


def draw_overlays(doc: pymupdf.Document, overlays: list[Overlay]) -> int:
    """Draw every overlay onto its template page; returns how many entries drew something."""
    drawn = 0
    for overlay in overlays:
        page = doc[overlay.page - 1]
        for glyph in overlay.glyphs:
            page.insert_text(
                (glyph.x, glyph.y), glyph.text, fontname=FONT, fontsize=overlay.font, color=BLACK
            )
        for rect in overlay.marks:
            _draw_x(page, rect)
        drawn += bool(overlay.glyphs or overlay.marks)
    return drawn


def select_pages(doc: pymupdf.Document, pages: tuple[int, ...]) -> None:
    """Keep only the 1-based template ``pages``, in that order (no-op when empty)."""
    if pages:
        doc.select([p - 1 for p in pages])


def form_page_count(spec: FormSpec, template_pages: int) -> int:
    """Pages the form part of the output has (before attachments)."""
    return len(spec.pages) or template_pages


def output_page(spec: FormSpec, template_page: int) -> int:
    """0-based output index of a 1-based template page."""
    return spec.pages.index(template_page) if spec.pages else template_page - 1


def entry_bounds(entry: InjectSpec) -> Rect:
    """Smallest rect covering every target of ``entry``."""
    rects = list(entry.rects().values())
    return (
        min(r[0] for r in rects),
        min(r[1] for r in rects),
        max(r[2] for r in rects),
        max(r[3] for r in rects),
    )


# ------------------------------------------------------------------ preflight


def _inside(rect: Rect, outer: pymupdf.Rect) -> bool:
    x0, y0, x1, y1 = rect
    return (
        x0 >= outer.x0 - _EDGE
        and y0 >= outer.y0 - _EDGE
        and x1 <= outer.x1 + _EDGE
        and y1 <= outer.y1 + _EDGE
    )


def _overlap(a: Rect, b: Rect) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _premarked(page: pymupdf.Page, rect: Rect) -> bool:
    """Whether the template page already draws a mark (any non-border line or curve) inside ``rect``."""
    return any(_is_interior_mark(points, rect) for points in _stroke_points(page))


def _stroke_points(page: pymupdf.Page) -> list[list[tuple[float, float]]]:
    """Endpoints (curves: all four control points) of every line and curve item on ``page``."""
    found: list[list[tuple[float, float]]] = []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] in ("l", "c"):
                found.append([(p.x, p.y) for p in item[1:]])
    return found


def _is_interior_mark(points: list[tuple[float, float]], rect: Rect) -> bool:
    """Whether a stroke lies within ``rect`` but is not a border stroke along one of its edges."""
    x0, y0, x1, y1 = rect
    if not all(x0 - _EDGE <= x <= x1 + _EDGE and y0 - _EDGE <= y <= y1 + _EDGE for x, y in points):
        return False
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    on_edge = (
        all(abs(x - x0) <= _BORDER for x in xs)
        or all(abs(x - x1) <= _BORDER for x in xs)
        or all(abs(y - y0) <= _BORDER for y in ys)
        or all(abs(y - y1) <= _BORDER for y in ys)
    )
    return not on_edge


def _rect_problems(entry: InjectSpec, rect: Rect, page: pymupdf.Page) -> list[str]:
    import pymupdf

    problems = []
    if not _inside(rect, page.rect):
        problems.append("bounds")
    width, height = rect[2] - rect[0], rect[3] - rect[1]
    small = entry.kind in ("checkbox", "choice") and min(width, height) < MIN_MARK_SIZE
    if small or (entry.kind == "text" and width <= 2 * entry.pad):
        problems.append("rect_size")
    has_text = bool(page.get_text("text", clip=pymupdf.Rect(*rect)).strip())
    # printed text can't be told from ours on readback; a premarked X would survive an unticked value
    if has_text or (entry.kind in ("checkbox", "choice") and _premarked(page, rect)):
        problems.append("occupied")
    if any(_overlap(rect, (w.rect.x0, w.rect.y0, w.rect.x1, w.rect.y1)) for w in page.widgets()):
        problems.append("widget")  # an opaque widget can hide the overlay unseen by readback
    return problems


def _entry_problems(entry: InjectSpec, page: pymupdf.Page) -> list[tuple[str, str]]:
    """(finding name, reason) for every geometry problem of one entry, each at most once."""
    found: dict[tuple[str, str], None] = {}
    if page.rotation:
        found[(entry.name, "rotated")] = None
    for sub, rect in entry.rects().items():
        name = f"{entry.name}.{sub}" if entry.kind == "choice" else entry.name
        for reason in _rect_problems(entry, rect, page):
            found[(name, reason)] = None
    rects = list(entry.rects().values())
    if entry.kind == "choice" and any(
        _overlap(a, b) for i, a in enumerate(rects) for b in rects[i + 1 :]
    ):
        found[(entry.name, "overlap")] = None
    return list(found)


def _overlapping_entries(entries: list[InjectSpec]) -> list[str]:
    """Names of entries whose target rects overlap another entry's on the same page."""
    found: dict[str, None] = {}
    for i, a in enumerate(entries):
        for b in entries[i + 1 :]:
            if a.page != b.page:
                continue
            if any(_overlap(ra, rb) for ra in a.rects().values() for rb in b.rects().values()):
                found[a.name] = None
                found[b.name] = None
    return list(found)


def check_targets(report: Report, spec: FormSpec, doc: pymupdf.Document) -> None:
    """E_INJECT_TARGET for every page, bounds, size, occupancy or cross-entry overlap problem of an overlay spec."""
    count = doc.page_count
    for number in spec.pages:
        if number > count:
            report.add("error", "E_INJECT_TARGET", "pages", reason="page_range")
    placed: list[InjectSpec] = []
    for entry in spec.inject.values():
        report.checked += 1
        if entry.page > count:
            report.add("error", "E_INJECT_TARGET", entry.name, reason="page_range")
        elif spec.pages and entry.page not in spec.pages:
            report.add("error", "E_INJECT_TARGET", entry.name, reason="page_dropped")
        else:
            placed.append(entry)
            for name, reason in _entry_problems(entry, doc[entry.page - 1]):
                report.add("error", "E_INJECT_TARGET", name, reason=reason)
    for name in _overlapping_entries(placed):
        report.add("error", "E_INJECT_TARGET", name, reason="overlap")


# ------------------------------------------------------------------ readback


def _squash(text: str) -> str:
    return " ".join(text.split())


def _segments(page: pymupdf.Page) -> list[tuple[float, float, float, float]]:
    """Every straight line segment on ``page`` as (x0, y0, x1, y1)."""
    return [
        (item[1].x, item[1].y, item[2].x, item[2].y)
        for drawing in page.get_drawings()
        for item in drawing["items"]
        if item[0] == "l"
    ]


def _lines_in(segments: list[tuple[float, float, float, float]], rect: Rect) -> int:
    x0, y0, x1, y1 = rect
    return sum(
        1
        for ax, ay, bx, by in segments
        if all(x0 - _EDGE <= x <= x1 + _EDGE for x in (ax, bx))
        and all(y0 - _EDGE <= y <= y1 + _EDGE for y in (ay, by))
    )


def _x_diagonals(rect: Rect) -> list[tuple[float, float, float, float]]:
    """The two inset diagonals ``_draw_x`` draws inside ``rect``."""
    x0, y0, x1, y1 = rect
    return [
        (x0 + MARK_INSET, y0 + MARK_INSET, x1 - MARK_INSET, y1 - MARK_INSET),
        (x0 + MARK_INSET, y1 - MARK_INSET, x1 - MARK_INSET, y0 + MARK_INSET),
    ]


def _same_segment(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> bool:
    """Whether ``a`` and ``b`` join the same two points, in either direction."""
    reversed_b = (b[2], b[3], b[0], b[1])
    return any(all(abs(p - q) <= _EDGE for p, q in zip(a, c, strict=True)) for c in (b, reversed_b))


def _diagonals_added(
    out_segments: list[tuple[float, float, float, float]],
    template_segments: list[tuple[float, float, float, float]],
    rect: Rect,
) -> bool:
    """Whether the output carries each expected diagonal once more than the template."""
    return all(
        sum(_same_segment(s, diagonal) for s in out_segments)
        - sum(_same_segment(s, diagonal) for s in template_segments)
        >= 1
        for diagonal in _x_diagonals(rect)
    )


def _text_ok(page: pymupdf.Page, overlay: Overlay) -> bool:
    import pymupdf

    return all(
        _squash(page.get_text("text", clip=pymupdf.Rect(*rect))) == _squash(want)
        for rect, want in overlay.text_probes
    )


def _marks_ok(
    out_segments: list[tuple[float, float, float, float]],
    template_segments: list[tuple[float, float, float, float]],
    overlay: Overlay,
) -> bool:
    return all(
        _lines_in(out_segments, rect) - _lines_in(template_segments, rect)
        == (_MARK_LINES if want else 0)
        and (not want or _diagonals_added(out_segments, template_segments, rect))
        for rect, want in overlay.mark_probes
    )


def verify_overlays(
    report: Report,
    spec: FormSpec,
    overlays: list[Overlay],
    template: pymupdf.Document,
    out: pymupdf.Document,
) -> None:
    """E_READBACK (text/comb) and E_CHECKBOX_STATE (checkbox/choice) per entry that reads back wrong."""
    cache: dict[tuple[int, int], list[tuple[float, float, float, float]]] = {}

    def segments(doc: pymupdf.Document, index: int) -> list[tuple[float, float, float, float]]:
        key = (id(doc), index)
        if key not in cache:
            cache[key] = _segments(doc[index])
        return cache[key]

    for overlay in overlays:
        report.checked += 1
        if (spec.pages and overlay.page not in spec.pages) or overlay.page > template.page_count:
            report.add("error", "E_INJECT_TARGET", overlay.key, reason="page_dropped")
            continue
        index = output_page(spec, overlay.page)
        if index >= out.page_count:
            report.add("error", "E_READBACK", overlay.key)
            continue
        if not _text_ok(out[index], overlay):
            report.add("error", "E_READBACK", overlay.key)
        if not _marks_ok(segments(out, index), segments(template, overlay.page - 1), overlay):
            report.add("error", "E_CHECKBOX_STATE", overlay.key)
