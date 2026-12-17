"""Bind checkbox/radio options to widgets by the printed label next to them.

On-state names are never trusted: a template can put the widget whose
on-state is ``Yes`` beside the printed **No**. A label binds the candidate
widget whose nearest printed word run equals it by whole-word token equality
(``no`` never matches ``not``). Bindings are computed from the BLANK template.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .inspect import FieldInfo
from .report import Finding, Report

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

    from .names import ChoiceSlot

_EDGE_PUNCT = re.compile(r"(^[\W_]+)|([\W_]+$)")
_RIGHT_EPS = 0.5


@dataclass(frozen=True)
class LabelBinding:
    """One label bound to one widget on the BLANK template."""

    key: str
    label: str
    info: FieldInfo | None


@dataclass(frozen=True)
class ChoiceBinding:
    """The widget and on-state an option ticks (None when unbound)."""

    key: str
    slot: str
    option: str
    info: FieldInfo | None
    state: str | None


def normalise_word(word: str) -> str:
    """Casefold and strip surrounding punctuation."""
    return _EDGE_PUNCT.sub("", word.casefold())


def label_tokens(label: str) -> tuple[str, ...]:
    """Normalised whole-word tokens of a label."""
    return tuple(t for t in (normalise_word(w) for w in label.split()) if t)


def _distance(
    rect: tuple[float, float, float, float], box: tuple[float, float, float, float]
) -> float:
    dx = max(box[0] - rect[2], rect[0] - box[2], 0.0)
    dy = max(box[1] - rect[3], rect[1] - box[3], 0.0)
    return math.hypot(dx, dy)


def _inside_any(
    run: tuple[float, float, float, float], boxes: list[tuple[float, float, float, float]]
) -> bool:
    """True when the centre of ``run`` lies inside one of ``boxes``."""
    cx, cy = (run[0] + run[2]) / 2, (run[1] + run[3]) / 2
    return any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes)


def _runs(words: list[Any], size: int) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Every run of ``size`` consecutive words on one line, normalised."""
    lines: dict[tuple[int, int], list[Any]] = {}
    for w in words:
        lines.setdefault((int(w[5]), int(w[6])), []).append(w)
    out: list[tuple[str, tuple[float, float, float, float]]] = []
    for line in lines.values():
        line.sort(key=lambda w: int(w[7]))
        tokens = [normalise_word(str(w[4])) for w in line]
        for start in range(len(line) - size + 1):
            window = line[start : start + size]
            toks = tokens[start : start + size]
            if not all(toks):
                continue
            box = (
                min(float(w[0]) for w in window),
                min(float(w[1]) for w in window),
                max(float(w[2]) for w in window),
                max(float(w[3]) for w in window),
            )
            out.append((" ".join(toks), box))
    return out


def _as_tuple(rect: Any) -> tuple[float, float, float, float]:
    if isinstance(rect, tuple):
        return rect
    return (float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))


def nearby_words(
    page: pymupdf.Page,
    rect: pymupdf.Rect | tuple[float, float, float, float],
    *,
    radius: float = 40.0,
    size: int = 1,
) -> list[tuple[str, float]]:
    """(normalised word run, distance) near ``rect``, nearest first (right of box on ties)."""
    box = _as_tuple(rect)
    widget_boxes = [_as_tuple(w.rect) for w in page.widgets() or []]
    scored: list[tuple[float, int, float, str]] = []
    for text, run_box in _runs(page.get_text("words"), size):
        if _inside_any(run_box, widget_boxes):
            continue  # a tick glyph or stale value drawn by a widget is not printed label text
        dist = _distance(box, run_box)
        if dist > radius:
            continue
        right = 0 if run_box[0] >= box[2] - _RIGHT_EPS else 1
        scored.append((round(dist, 3), right, run_box[0], text))
    scored.sort()
    return [(text, dist) for dist, _right, _x, text in scored]


def label_for(page: pymupdf.Page, info: FieldInfo, *, size: int = 1) -> str | None:
    """Nearest printed word run (``size`` words) for a widget, normalised."""
    found = nearby_words(page, info.rect, size=size)
    return found[0][0] if found else None


def _label_hits(
    doc: pymupdf.Document, cands: list[FieldInfo], tokens: tuple[str, ...], norm: str
) -> list[FieldInfo]:
    """Candidates whose nearest printed run equals the label."""
    if not tokens:
        return []
    return [info for info in cands if label_for(doc[info.page - 1], info, size=len(tokens)) == norm]


def resolve_labels(
    doc: pymupdf.Document, candidates: dict[str, list[FieldInfo]], labels: dict[str, str]
) -> tuple[list[LabelBinding], list[Finding]]:
    """Bind each key's label to the one candidate whose nearest run equals it."""
    report = Report("preflight")
    bindings: list[LabelBinding] = []
    owner: dict[int, str] = {}
    shared = Counter(" ".join(label_tokens(label)) for label in labels.values())
    for key, label in labels.items():
        tokens = label_tokens(label)
        norm = " ".join(tokens)
        # two options printing the same label cannot be told apart by proximity
        if tokens and shared[norm] > 1:
            hits: list[FieldInfo] = []
            code = "E_LABEL_AMBIGUOUS"
        else:
            hits = _label_hits(doc, candidates.get(key, []), tokens, norm)
            ambiguous = len(hits) > 1 or (hits and hits[0].xref in owner)
            code = "E_LABEL_AMBIGUOUS" if ambiguous else "E_LABEL_NOT_FOUND"
        if len(hits) != 1 or hits[0].xref in owner:
            report.add("error", code, key, label=label)
            bindings.append(LabelBinding(key, norm, None))
            continue
        info = hits[0]
        owner[info.xref] = key
        bindings.append(LabelBinding(key, norm, info))
        report.add("info", "I_LABEL_MAP", key, label=label, pdf=info.name, page=info.page)
    return bindings, list(report.findings)


def _state_for(report: Report, key: str, info: FieldInfo, on: str | None) -> str | None:
    if on is not None:
        if on not in info.on_states:
            report.add(
                "error", "E_KIND_MISMATCH", key, pdf=info.name, kind="on", widget_type=info.type
            )
            return None
        return on
    if len(info.on_states) != 1:
        report.add("error", "E_KIND_MISMATCH", key, pdf=info.name, kind="on", widget_type=info.type)
        return None
    return info.on_states[0]


def _unlabelled(
    report: Report, key: str, on: str | None, cands: tuple[FieldInfo, ...], used: dict[int, str]
) -> FieldInfo | None:
    """Bind an option with no label: its only candidate, else the one carrying ``on``.

    ``used`` maps an already-bound widget xref to its option key; binding a
    widget another option holds is ``E_LABEL_AMBIGUOUS``.
    """
    report.add("warn", "W_NO_LABEL", key)
    hits = (
        list(cands)
        if len(cands) == 1
        else [c for c in cands if on is not None and on in c.on_states]
    )
    if len(hits) != 1:
        code = "E_LABEL_AMBIGUOUS" if hits else "E_LABEL_NOT_FOUND"
        report.add("error", code, key, label="")
        return None
    info = hits[0]
    if used.setdefault(info.xref, key) != key:
        report.add("error", "E_LABEL_AMBIGUOUS", key, label="")
        return None
    return info


def bind_choices(
    doc: pymupdf.Document, slots: list[ChoiceSlot]
) -> tuple[list[ChoiceBinding], list[Finding]]:
    """Bind every option of every slot to a widget and its on-state.

    Labelled options bind by proximity (``resolve_labels``); an option with no
    label gets ``W_NO_LABEL`` and binds its single candidate or the candidate
    carrying its asserted ``on`` state. Distinct options of one slot must bind
    distinct widgets.
    """
    report = Report("preflight")
    out: list[ChoiceBinding] = []
    for slot in slots:
        labelled = {o.key: o.label for o in slot.options if o.label}
        cands = {o.key: list(o.candidates) for o in slot.options}
        bindings, findings = resolve_labels(doc, cands, labelled) if labelled else ([], [])
        report.extend(findings)
        bound = {b.key: b.info for b in bindings}
        used: dict[int, str] = {b.info.xref: b.key for b in bindings if b.info is not None}
        for opt in slot.options:
            if opt.label:
                info = bound.get(opt.key)
            else:
                info = _unlabelled(report, opt.key, opt.on, opt.candidates, used)
            state = _state_for(report, opt.key, info, opt.on) if info is not None else None
            out.append(ChoiceBinding(opt.key, slot.key, opt.option, info if state else None, state))
    return out, list(report.findings)
