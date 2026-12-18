"""AcroForm field filling helpers for PDF templates.

Many PDF templates ship with a single default font size applied to every text
widget, sized for the widest field on the form. Narrow cells -- a three-part
phone number, a yyyy/mm/dd date triple -- then render with their contents
pressed against the cell walls, or clipped outright, while wide name fields
look fine. The fix is per-field sizing: shrink only the fields whose cells are
narrow, and leave the rest alone. The caller supplies the size table; this
module carries no knowledge of any particular form.

PyMuPDF is imported lazily so importing this module never requires it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

__all__ = [
    "FALLBACK_FONT_SIZE",
    "fill_text_fields",
    "font_size_for",
    "format_da",
    "pdf_string",
    "set_checkbox",
    "set_checkbox_xref",
    "set_text_field",
    "set_text_xref",
]

# Generic template default, applied to any field the caller's size table does
# not match. It has no meaning for any particular form.
FALLBACK_FONT_SIZE = 9


def font_size_for(
    field_name: str,
    sizes: Mapping[str, int],
    fallback: int = FALLBACK_FONT_SIZE,
) -> int:
    """Return the point size for ``field_name`` by longest matching prefix.

    ``sizes`` maps field-name prefixes to point sizes; there is no default
    table. Longest-prefix wins, so a specific rule such as ``"row.year"``
    overrides a broader ``"row."`` without depending on mapping order.

    >>> font_size_for("row.year2", {"row.": 9, "row.year": 7})
    7
    >>> font_size_for("name", {"row.": 7})
    9
    """
    match = ""
    for prefix in sizes:
        if field_name.startswith(prefix) and len(prefix) > len(match):
            match = prefix
    return sizes[match] if match else fallback


def pdf_string(value: str) -> str:
    """Wrap ``value`` as a PDF literal string, escaping what must be escaped.

    Inside a literal string ``\\``, ``(`` and ``)`` are syntax, so a value
    carrying them cannot be interpolated raw. The failure modes are not
    symmetric and neither is loud:

    * a lone backslash is consumed as an escape introducer, so ``back\\slash``
      is stored as ``backslash`` -- silent data loss, no error raised;
    * an unbalanced ``)`` closes the string early and the rest is parsed as
      dictionary syntax, raising ``FzErrorSyntax: invalid key in dict``;
    * *balanced* parens happen to round-trip intact, which is what makes this
      easy to miss -- ``Smith (Jr)`` works, ``Smith (Jr`` does not.

    Names carrying either character are ordinary, so escape rather than
    reject.

    >>> pdf_string("Smith (Jr)")
    '(Smith \\\\(Jr\\\\))'
    >>> pdf_string("plain")
    '(plain)'
    """
    escaped = value.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    return f"({escaped})"


def format_da(size: int, font: str = "Helv", color: str = "0 g") -> str:
    """Build a ``/DA`` default-appearance value as a parenthesized PDF string.

    The parentheses are required. ``xref_set_key`` writes the value verbatim,
    so a bare ``0 g /Helv 7 Tf`` is not a PDF string literal and silently
    stores null -- which makes viewers auto-size the text *larger* than the
    template default, the opposite of the intent.

    >>> format_da(7)
    '(0 g /Helv 7 Tf)'
    """
    return pdf_string(f"{color} /{font} {size} Tf")


def _widget_index(doc: pymupdf.Document) -> list[tuple[str, int, str, list[str]]]:
    """Snapshot (field_name, xref, field_type, on_states) for every widget.

    Collected once up front because ``xref_set_key`` invalidates the live
    widget objects returned by ``page.widgets()`` -- including
    ``button_states()``, which is why the on-states are captured here rather
    than read back later.
    """
    return [
        (w.field_name, w.xref, w.field_type_string, _on_states(w))
        for pno in range(doc.page_count)
        for w in (doc[pno].widgets() or [])
    ]


def _on_states(widget: Any) -> list[str]:
    """Return a checkbox widget's non-``Off`` appearance states.

    ``button_states()`` returns None for non-button widgets, and for buttons
    may return a dict whose "normal" value is itself None -- so neither
    ``or {}`` nor ``.get(..., [])`` alone is enough to make this total.
    """
    states = widget.button_states()
    if not isinstance(states, dict):
        return []
    normal = states.get("normal") or []
    return [s for s in normal if s != "Off"]


def set_text_xref(doc: pymupdf.Document, xref: int, value: str, size: int) -> None:
    """Write ``/V``, ``/DA`` and ``/AP null`` for one text widget ``xref``.

    ``/V`` is escaped through :func:`pdf_string` and ``/DA`` is built by
    :func:`format_da`. The cached appearance stream is dropped so the viewer
    regenerates it from the value and ``/DA`` just written.
    """
    doc.xref_set_key(xref, "V", pdf_string(value))
    doc.xref_set_key(xref, "DA", format_da(size))
    doc.xref_set_key(xref, "AP", "null")


def set_checkbox_xref(doc: pymupdf.Document, xref: int, state: str | None) -> None:
    """Write ``/AS``, ``/V`` and ``/AP null`` for one checkbox widget ``xref``.

    ``state=None`` (or ``"Off"``) clears the box. With ``/AP`` dropped the
    output no longer exposes the widget's on-states, so a reader that must
    verify the state reads the on-states from the blank template instead.
    """
    target = state if state and state != "Off" else "Off"
    doc.xref_set_key(xref, "AS", f"/{target}")
    doc.xref_set_key(xref, "V", f"/{target}" if target != "Off" else "null")
    doc.xref_set_key(xref, "AP", "null")


def set_text_field(
    doc: pymupdf.Document,
    field_name: str,
    value: str,
    *,
    sizes: Mapping[str, int],
    index: Iterable[tuple[str, int, str, list[str]]] | None = None,
) -> int:
    """Set every text widget named ``field_name`` to ``value``, sized to fit.

    ``sizes`` is required: a field it does not match uses
    ``FALLBACK_FONT_SIZE``. Returns the number of widgets written. Zero means
    the name matched nothing -- worth asserting on, since a renamed field on a
    new template version fails silently otherwise.
    """
    widgets = list(index) if index is not None else _widget_index(doc)
    size = font_size_for(field_name, sizes)
    written = 0
    for name, xref, ftype, _states in widgets:
        if name != field_name or ftype not in ("Text", "ComboBox"):
            continue
        set_text_xref(doc, xref, value, size)
        written += 1
    return written


def fill_text_fields(
    doc: pymupdf.Document,
    values: Mapping[str, str],
    *,
    sizes: Mapping[str, int],
    require_all: bool = True,
) -> dict[str, int]:
    """Fill many text fields, returning ``{field_name: widgets_written}``.

    ``sizes`` is required (see :func:`set_text_field`). With ``require_all``
    (the default), a field that matched no widget raises ``KeyError`` rather
    than being skipped quietly.
    """
    index = _widget_index(doc)
    counts = {
        name: set_text_field(doc, name, value, sizes=sizes, index=index)
        for name, value in values.items()
    }
    if require_all:
        missing = sorted(n for n, c in counts.items() if c == 0)
        if missing:
            raise KeyError(f"no widget matched field name(s): {', '.join(missing)}")
    return counts


def set_checkbox(
    doc: pymupdf.Document,
    field_name: str,
    on_state: str | None,
    *,
    index: Iterable[tuple[str, int, str, list[str]]] | None = None,
) -> int:
    """Tick the widget whose on-state is ``on_state``; clear its siblings.

    Yes/No pairs often share one field name and are distinguished only by
    their on-state, so setting the *field* ticks both boxes at once. Writing
    each widget's xref individually is what keeps that from happening.

    Pass ``on_state=None`` to clear every widget with this name.

    Note the on-state name is not a label: a template can place the widget
    whose on-state is ``Yes`` beside the printed **No**. Confirm against a
    render or the printed label, not the name.
    """
    widgets = list(index) if index is not None else _widget_index(doc)
    written = 0
    for name, xref, ftype, states in widgets:
        if name != field_name or ftype != "CheckBox":
            continue
        state = states[0] if states else None
        target = state if (on_state is not None and state == on_state) else None
        set_checkbox_xref(doc, xref, target)
        written += 1
    return written
