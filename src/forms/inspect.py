"""List AcroForm widgets (structure only) and draft a starter form spec.

Nothing here reads a widget's current value into its output: ``FieldInfo``
carries names, types, on-states and geometry only.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from .spec_model import FieldSpec, FormSpec, MatchMode, OptionSpec

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

# PyMuPDF field_type_string -> FieldInfo.type
_TYPE_NAMES: dict[str, str] = {
    "Text": "text",
    "CheckBox": "checkbox",
    "RadioButton": "radio",
    "ComboBox": "combobox",
    "ListBox": "listbox",
    "Button": "button",
    "PushButton": "button",
    "Signature": "signature",
}

# PDF text field flag bit 25 (1-based): comb.
_COMB_FLAG = 1 << 24

_STARTER_FONT = 9


@dataclass(frozen=True)
class FieldInfo:
    """One AcroForm widget, structure only (never the current value)."""

    name: str
    short: str
    type: str
    on_states: tuple[str, ...]
    max_len: int | None
    comb: bool
    width: float
    page: int
    xref: int
    rect: tuple[float, float, float, float]
    font_size: float | None


def _on_states(widget: Any) -> tuple[str, ...]:
    states = widget.button_states()
    if not isinstance(states, dict):
        return ()
    normal = states.get("normal") or []
    return tuple(s for s in normal if s != "Off")


def _field_info(widget: Any, page_no: int) -> FieldInfo:
    ftype = _TYPE_NAMES.get(widget.field_type_string, "button")
    rect = widget.rect
    is_text = ftype == "text"
    max_len = int(widget.text_maxlen or 0) if is_text else 0
    size = float(widget.text_fontsize or 0)
    name = widget.field_name or ""
    return FieldInfo(
        name=name,
        short=name.rsplit(".", 1)[-1],
        type=ftype,
        on_states=_on_states(widget) if ftype in ("checkbox", "radio") else (),
        max_len=max_len or None,
        comb=bool(is_text and int(widget.field_flags or 0) & _COMB_FLAG),
        width=float(rect.width),
        page=page_no + 1,
        xref=int(widget.xref),
        rect=(float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)),
        font_size=size if size > 0 else None,
    )


def list_fields_doc(doc: pymupdf.Document) -> list[FieldInfo]:
    """All widgets across pages of an open document, in page/reading order."""
    out: list[FieldInfo] = []
    for pno in range(doc.page_count):
        for widget in doc[pno].widgets() or []:
            out.append(_field_info(widget, pno))
    return out


def open_pdf(pdf_path: str | os.PathLike[str]) -> pymupdf.Document:
    """Open ``pdf_path`` as a PDF. FileNotFoundError / ValueError('not a PDF')."""
    import pymupdf

    path = os.fspath(pdf_path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception:
        raise ValueError("not a PDF") from None
    if not doc.is_pdf:
        doc.close()
        raise ValueError("not a PDF")
    return doc


def list_fields(pdf_path: str | os.PathLike[str]) -> list[FieldInfo]:
    """All widgets across pages in page/reading order."""
    doc = open_pdf(pdf_path)
    try:
        return list_fields_doc(doc)
    finally:
        doc.close()


def has_xfa(doc: pymupdf.Document) -> bool:
    """True when the AcroForm carries an /XFA entry."""
    cat = doc.pdf_catalog()
    if cat <= 0:
        return False
    kind, _value = doc.xref_get_key(cat, "AcroForm/XFA")
    return kind != "null"


def _suffix_matches(suffix: str, name: str) -> bool:
    segs = suffix.split(".")
    parts = name.split(".")
    return len(parts) >= len(segs) and parts[-len(segs) :] == segs


def unique_suffix(name: str, all_names: list[str]) -> str:
    """Shortest trailing-segment suffix of ``name`` unique among ``all_names``."""
    distinct = set(all_names) | {name}
    segs = name.split(".")
    for k in range(1, len(segs) + 1):
        suffix = ".".join(segs[-k:])
        if sum(1 for other in distinct if _suffix_matches(suffix, other)) == 1:
            return suffix
    return name


def _sanitise(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")
    if not cleaned:
        cleaned = "field"
    if cleaned[0].isdigit():
        cleaned = "f_" + cleaned
    return cleaned


def _unique_key(base: str, taken: set[str]) -> str:
    key = base
    n = 2
    while key in taken:
        key = f"{base}_{n}"
        n += 1
    taken.add(key)
    return key


def _starter_field(name: str, pdf: str, group: list[FieldInfo]) -> FieldSpec | None:
    """FieldSpec for one widget group, or None when the group is ignored."""
    first = group[0]
    font = round(first.font_size) if first.font_size else _STARTER_FONT
    if first.type in ("text", "combobox"):
        if first.type == "text" and first.comb and first.max_len:
            return FieldSpec(name=name, pdf=pdf, kind="comb", font=font, length=first.max_len)
        limits = [info.max_len for info in group if info.max_len is not None]
        return _starter_text(
            name, pdf, font, min(info.width for info in group), min(limits, default=None)
        )
    if first.type == "checkbox" and len(group) == 1:
        on = first.on_states[0] if len(first.on_states) == 1 else None
        return FieldSpec(name=name, pdf=pdf, kind="checkbox", on=on)
    if first.type in ("checkbox", "radio"):
        options = _group_options(group)
        return FieldSpec(name=name, pdf=pdf, kind="choice", options=options) if options else None
    return None


def _starter_text(name: str, pdf: str, font: int, width: float, limit: int | None) -> FieldSpec:
    """Text field with the largest max_len preflight accepts at ``font``, capped at /MaxLen."""
    from .preflight import max_fitting_len

    field = FieldSpec(name=name, pdf=pdf, kind="text", font=font)
    fit = max_fitting_len(field, width, limit)
    return replace(field, max_len=fit) if fit else field


def _group_options(group: list[FieldInfo]) -> dict[str, OptionSpec]:
    """One unlabelled option per distinct on-state of a radio/checkbox group."""
    states = dict.fromkeys(state for info in group for state in info.on_states)
    taken: set[str] = set()
    return {
        _unique_key(_sanitise(state), taken): OptionSpec(label=None, on=state) for state in states
    }


def starter_spec(
    fields: list[FieldInfo], template_path: str, template_sha256: str, form_id: str
) -> FormSpec:
    """Draft FormSpec skeleton; each widget's pdf is its shortest unique suffix."""
    match: MatchMode = "short" if any("[0]" in f.name for f in fields) else "full"
    groups: dict[str, list[FieldInfo]] = {}
    for info in fields:
        groups.setdefault(info.name, []).append(info)
    names = list(groups)
    specs: dict[str, FieldSpec] = {}
    ignore: list[str] = []
    taken: set[str] = set()
    for full_name, group in groups.items():
        suffix = unique_suffix(full_name, names)
        pdf = suffix if match == "short" else full_name
        logical = _unique_key(_sanitise(suffix), taken)
        field = _starter_field(logical, pdf, group)
        if field is None:
            ignore.append(pdf)
        else:
            specs[logical] = field
    return FormSpec(
        form=form_id,
        template_path=template_path,
        template_sha256=template_sha256,
        match=match,
        fields=specs,
        tables={},
        ignore=tuple(ignore),
        rules=(),
        inject={},
        source_path="",
    )


def page_sizes(pdf_path: str | os.PathLike[str]) -> list[tuple[float, float]]:
    """(width, height) in points of every page, in order."""
    doc = open_pdf(pdf_path)
    try:
        return [
            (float(doc[n].rect.width), float(doc[n].rect.height)) for n in range(doc.page_count)
        ]
    finally:
        doc.close()


def overlay_starter_spec(
    pages: int, template_path: str, template_sha256: str, form_id: str
) -> FormSpec:
    """Draft FormSpec for a widget-less template: every page kept, no inject entries yet."""
    return FormSpec(
        form=form_id,
        template_path=template_path,
        template_sha256=template_sha256,
        match="full",
        fields={},
        tables={},
        ignore=(),
        rules=(),
        inject={},
        source_path="",
        pages=tuple(range(1, pages + 1)),
    )
