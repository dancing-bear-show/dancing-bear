"""PyMuPDF widget helpers, blank-template builders and the ambiguous-label PDF.

Synthetic AcroForm fixtures for the forms domain.

Every PDF, name, label and value here is invented. PDFs are built with
PyMuPDF (imported lazily inside functions) so importing this module is free.

"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

PAGE_W = 612.0
PAGE_H = 792.0


# ---------------------------------------------------------------------------
# low-level PyMuPDF helpers
# ---------------------------------------------------------------------------


def _widget_type(kind: str) -> int:
    import pymupdf

    return {
        "text": pymupdf.PDF_WIDGET_TYPE_TEXT,
        "checkbox": pymupdf.PDF_WIDGET_TYPE_CHECKBOX,
        "radio": pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON,
        "button": pymupdf.PDF_WIDGET_TYPE_BUTTON,
    }[kind]


def _add(
    page: Any, name: str, kind: str, x: float, y: float, w: float = 120, h: float = 16, **attrs: Any
) -> Any:
    """Add one widget named ``name`` at (x, y) with size (w, h)."""
    import pymupdf

    widget = pymupdf.Widget()
    widget.field_name = name
    widget.field_type = _widget_type(kind)  # noqa
    widget.rect = pymupdf.Rect(x, y, x + w, y + h)
    for key, value in attrs.items():
        setattr(widget, key, value)
    return page.add_widget(widget)


def _label(page: Any, widget: Any, text: str, size: float = 10) -> None:
    """Print ``text`` just right of a button widget (the proximity-check label)."""
    page.insert_text((widget.rect.x1 + 4, widget.rect.y1 - 3), text, fontsize=size)


def _caption(page: Any, y: float, text: str) -> None:
    page.insert_text((20, y + 11), text, fontsize=8)


def _set_on_state(doc: Any, xref: int, state: str) -> None:
    """Rename a button widget's non-Off appearance state to ``state``; leave it Off."""
    raw = doc.xref_get_key(xref, "AP/N")[1]
    refs = re.findall(r"/(\w+)\s+(\d+) 0 R", raw)
    off = next(ref for name, ref in refs if name == "Off")
    on = next(ref for name, ref in refs if name != "Off")
    doc.xref_set_key(xref, "AP/N", f"<</Off {off} 0 R/{state} {on} 0 R>>")
    doc.xref_set_key(xref, "AS", "/Off")


def _text_len(text: str, size: float) -> float:
    import pymupdf

    return pymupdf.get_text_length(text, fontname="helv", fontsize=size)


# ---------------------------------------------------------------------------
# template builders (return the open document)
# ---------------------------------------------------------------------------


def _doc_flat() -> Any:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    x, y = 150.0, 30.0

    def row(name: str, caption: str, kind: str = "text", w: float = 120, **attrs: Any) -> Any:
        nonlocal y
        _caption(page, y, caption)
        widget = _add(page, name, kind, x, y, w, 16, **attrs)
        y += 21
        return widget

    row("lastName", "member name", w=300)
    row("certNumber", "member id", w=160, text_maxlen=8, field_flags=pymupdf.PDF_TX_FIELD_IS_COMB)
    for part, w in (("1", 30), ("2", 24), ("3", 40)):
        _add(page, f"1.taxid.{part}", "text", x + 60 * (int(part) - 1), y, w, 16)
    _caption(page, y, "tax id")
    y += 21
    for part, w in (("year", 36), ("month", 24), ("day", 24)):
        _add(page, f"4.DOB.{part}", "text", x + {"year": 0, "month": 50, "day": 90}[part], y, w, 16)
    _caption(page, y, "birth date")
    y += 21
    row("5.date", "signed on", w=80)
    row("3.total_claimed.5", "total", w=90)
    row("3.plan_paid", "plan paid", w=90)
    row("3.balance", "balance", w=90)
    _add(page, "6.refund.dollars", "text", x, y, 70, 16)
    _add(page, "6.refund.cents", "text", x + 80, y, 30, 16)
    _caption(page, y, "refund")
    y += 21
    for opt, text, kind in (("yes", "Yes", "checkbox"), ("no", "No", "checkbox")):
        box = _add(page, f"2.other_plan_{opt}", kind, x + (0 if opt == "yes" else 70), y, 12, 12)
        _label(page, box, text)
    _caption(page, y, "other plan")
    y += 21
    for i, (text, state) in enumerate((("Self", "Choice1"), ("Spouse", "Choice2"))):
        box = _add(page, "2.relationship", "radio", x + 70 * i, y, 12, 12)
        _set_on_state(doc, box.xref, state)
        _label(page, box, text)
    _caption(page, y, "relationship")
    y += 21
    agree = _add(page, "7.agree", "checkbox", x, y, 12, 12)
    _label(page, agree, "Agree")
    y += 21
    row("otherPlanName", "other plan name", w=230)
    row("3.item_count", "item count", w=30)
    for i in range(3):
        _add(page, f"3.item_date.{i}", "text", x, y, 80, 16)
        _add(page, f"3.total_claimed.{i}", "text", x + 100, y, 90, 16)
        y += 21
    row("signature", "signature", w=120)
    row("ClearData", "clear", "button", w=60)
    row("office_use.note", "office use", w=120)
    return doc


def _doc_xfa() -> Any:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    _add(doc[0], "topmostSubform[0].Page1[0].f1_14[0]", "text", 100, 100, 120)
    _add(doc[0], "topmostSubform[0].Page1[0].f1_15[0]", "text", 100, 130, 120)
    _add(doc[1], "topmostSubform[0].Page2[0].f1_14[0]", "text", 100, 100, 120)
    stream = doc.get_new_xref()
    doc.update_object(stream, "<<>>")
    doc.update_stream(stream, b"<xdp:xdp xmlns:xdp='urn:invented'/>")
    doc.xref_set_key(doc.pdf_catalog(), "AcroForm/XFA", f"[(datasets) {stream} 0 R]")
    return doc


def _doc_comb() -> Any:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    _add(
        page,
        "member_id",
        "text",
        100,
        100,
        160,
        16,
        text_maxlen=8,
        field_flags=pymupdf.PDF_TX_FIELD_IS_COMB,
    )
    _add(page, "note", "text", 100, 130, 100, 16)
    return doc


def _doc_radio() -> Any:
    doc = _new_page_doc()
    page = doc[0]
    for i, (text, state) in enumerate((("Cash", "c1"), ("Card", "c2"), ("Cheque", "c3"))):
        box = _add(page, "pay_method", "radio", 100, 100 + 30 * i, 12, 12)
        _set_on_state(doc, box.xref, state)
        _label(page, box, text)
    return doc


def _new_page_doc() -> Any:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page()
    return doc


def _doc_swapped() -> Any:
    """Two-widget radio group whose on-states disagree with the printed labels.

    The widget printed next to "No" has on-state "Yes", and the widget printed
    next to "Yes" has on-state "No".
    """
    doc = _new_page_doc()
    page = doc[0]
    top = _add(page, "consent", "radio", 100, 100, 12, 12)
    _set_on_state(doc, top.xref, "Yes")
    _label(page, top, "No")
    bottom = _add(page, "consent", "radio", 100, 160, 12, 12)
    _set_on_state(doc, bottom.xref, "No")
    _label(page, bottom, "Yes")
    return doc


def _doc_stride() -> Any:
    doc = _new_page_doc()
    page = doc[0]
    _add(page, "form_title", "text", 100, 60, 150)
    for i, number in enumerate((3, 11, 19)):
        _add(page, f"f1_{number:02d}[0]", "text", 100, 100 + 25 * i, 80)
    for i, name in enumerate(("fee_a", "fee_b", "fee_c2")):
        _add(page, name, "text", 220, 100 + 25 * i, 80)
    return doc


def _doc_zero() -> Any:
    doc = _new_page_doc()
    doc[0].insert_text((72, 72), "flat page with no form fields", fontsize=10)
    return doc


def _doc_option() -> Any:
    doc = _new_page_doc()
    page = doc[0]
    for i, (name, text) in enumerate(
        (("opt_mail", "Mail"), ("opt_pickup", "Pickup"), ("opt_courier", "Courier"))
    ):
        box = _add(page, name, "checkbox", 100, 100 + 30 * i, 12, 12)
        _label(page, box, text)
    return doc


def _doc_shared() -> Any:
    """'Yes' and 'No' printed as ONE text span, boxes either side; plus a lone 'Not' box."""
    doc = _new_page_doc()
    page = doc[0]
    size = 11.0
    gap = " " * 10
    x0, baseline = 120.0, 112.0
    page.insert_text((x0, baseline), f"Yes{gap}No", fontsize=size)
    yes_w = _text_len("Yes", size)
    gap_w = _text_len(gap, size)
    box = 10.0
    _add(page, "yn_yes", "checkbox", x0 - 4 - box, baseline - 9, box, box)
    _add(page, "yn_no", "checkbox", x0 + yes_w + gap_w - 4 - box, baseline - 9, box, box)
    if gap_w <= 2 * box:  # the second box must sit nearer to "No" than to "Yes"
        raise AssertionError("gap too small for the shared-span fixture")
    third = _add(page, "third_box", "checkbox", 120, 300, 12, 12)
    _label(page, third, "Not")
    return doc


def build_ambiguous_label_pdf(path: str | Path) -> None:
    """One printed word "Maybe" with an identical checkbox on each side (label is nearest to both)."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((120, 112), "Maybe", fontsize=11)
    width = _text_len("Maybe", 11)
    _add(page, "left_box", "checkbox", 120 - 4 - 10, 103, 10, 10)
    _add(page, "right_box", "checkbox", 120 + width + 4, 103, 10, 10)
    doc.save(str(path))
    doc.close()
