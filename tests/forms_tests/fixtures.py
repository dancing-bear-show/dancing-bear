"""Synthetic AcroForm fixtures for the forms domain.

Every PDF, name, label and value here is invented. PDFs are built with
PyMuPDF (imported lazily inside functions) so importing this module is free.

Public API (spec.md section G):

    build_flat_form / build_xfa_form / build_comb_form / build_radio_form
    build_swapped_checkbox_form / build_stride_form / build_zero_widget_pdf
    build_option_pdf_form / build_shared_label_span_form
    make_spec(name) -> YAML text     make_fill(name, **overrides) -> YAML text
    make_attachment(path, pages=1, tag="a", image=False) -> Path

Template bytes are cached per process: PyMuPDF embeds a random document id,
so two builds of the same fixture differ, and ``template.sha256`` in a spec
must name the bytes that were actually written.

Run ``./bin/py tests/forms_tests/fixtures.py --out-dir DIR`` to write every
fixture (template, spec, fill, attachments) under ``DIR/<name>/``.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import io
import json
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PAGE_W = 612.0
PAGE_H = 792.0
SENTINEL_PREFIX = "QZXQ7"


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


@dataclass(frozen=True)
class FixtureDef:
    """One synthetic form: template builder, form id and the spec/fill texts."""

    name: str
    form: str
    builder: Any
    spec: str
    fill: dict[str, Any]


SPEC_FLAT = """\
form: sample-claim
template:
  path: @TEMPLATE@
  sha256: @SHA@
match: full
fields:
  member_name: {pdf: lastName, kind: text, font: 9, required: true, max_len: 30}
  member_id: {pdf: certNumber, kind: comb, length: 8, font: 10, required: true}
  tax_id: {pdf: "1.taxid.{part}", kind: split, widths: [3, 2, 4], charset: digits, font: 9}
  claimant_dob: {pdf: "4.DOB.{part}", kind: date-split, parts: [year, month, day], font: 7, required: true}
  signed_on: {pdf: "5.date", kind: date, order: ymd, sep: "-", font: 8}
  total: {pdf: "3.total_claimed.5", kind: money, decimals: 2, thousands: ",", font: 8, required: true}
  plan_paid: {pdf: "3.plan_paid", kind: money, decimals: 2, font: 8}
  balance: {pdf: "3.balance", kind: money, decimals: 2, allow_negative: true, negative: paren, font: 8}
  refund: {pdf: "6.refund.{part}", kind: money, split: dollars_cents, decimals: 2, font: 8}
  other_plan:
    kind: choice
    required: true
    options:
      "yes": {label: "Yes", pdf: "2.other_plan_yes"}
      "no": {label: "No", pdf: "2.other_plan_no"}
  relationship:
    pdf: "2.relationship"
    kind: choice
    options:
      self: {label: "Self", on: "Choice1"}
      spouse: {label: "Spouse", on: "Choice2"}
  agree: {pdf: "7.agree", kind: checkbox, label: "Agree"}
  plan_name: {pdf: otherPlanName, kind: text, max_len: 25, required_if: {when: other_plan, is: "yes"}}
  item_count: {pdf: "3.item_count", kind: integer, max_digits: 2}
tables:
  items:
    slots: 3
    min_rows: 1
    unused_slots: clear
    row:
      date: {pdf: "3.item_date.{i}", kind: date, order: ymd, sep: "-", font: 8, required: true}
      amount: {pdf: "3.total_claimed.{i}", kind: money, decimals: 2, font: 8, required: true}
ignore:
  - signature
  - ClearData
  - {prefix: "office_use."}
rules:
  - sum: {of: items.amount, equals: total}
  - sum: {of: [plan_paid, balance], equals: total}
  - difference: {a: total, minus: [plan_paid], equals: balance}
  - count: {of: items, equals: item_count}
"""

SPEC_XFA = """\
form: xfa-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
match: short
fields:
  first: {pdf: "Page1[0].f1_14[0]", kind: text, max_len: 10}
  second: {pdf: "Page2[0].f1_14[0]", kind: text, max_len: 10}
  third: {pdf: "f1_15[0]", kind: text, max_len: 10}
"""

SPEC_COMB = """\
form: comb-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  member_id: {pdf: member_id, kind: comb, length: 8, required: true, font: 10}
  note: {pdf: note, kind: text, max_len: 8}
"""

SPEC_RADIO = """\
form: radio-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  pay_method:
    pdf: pay_method
    kind: choice
    required: true
    options:
      cash: {label: "Cash", on: "c1"}
      card: {label: "Card", on: "c2"}
      cheque: {label: "Cheque", on: "c3"}
"""

SPEC_SWAPPED = """\
form: swapped-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  consent:
    pdf: consent
    kind: choice
    required: true
    options:
      "yes": {label: "Yes"}
      "no": {label: "No"}
"""

SPEC_STRIDE = """\
form: stride-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  title: {pdf: form_title, kind: text, max_len: 16}
tables:
  lines:
    slots: 3
    stride: 8
    unused_slots: clear
    row:
      code: {pdf: "f1_{f:02}[0]", base: 3, kind: text, max_len: 6, font: 8}
      fee: {slot_pdf: ["fee_a", "fee_b", "fee_c2"], kind: money, decimals: 2, font: 8}
"""

SPEC_ZERO = """\
form: zero-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  title: {pdf: title, kind: text, max_len: 20}
"""

SPEC_OPTION = """\
form: option-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  delivery:
    kind: choice
    required: true
    options:
      mail: {label: "Mail", pdf: opt_mail}
      pickup: {label: "Pickup", pdf: opt_pickup}
      courier: {label: "Courier", pdf: opt_courier}
"""

SPEC_SHARED = """\
form: shared-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  agree:
    kind: choice
    required: true
    options:
      "yes": {label: "Yes", pdf: yn_yes}
      "no": {label: "No", pdf: yn_no}
ignore:
  - third_box
"""

FLAT_FILL: dict[str, Any] = {
    "form": "sample-claim",
    "values": {
        "member_name": "Testperson",
        "member_id": "AB123456",
        "tax_id": "000-11-2222",
        "claimant_dob": "1990-02-03",
        "signed_on": "2026-01-15",
        "total": "1200.50",
        "plan_paid": "1000.00",
        "balance": "200.50",
        "refund": "12.34",
        "other_plan": "no",
        "relationship": "self",
        "agree": "yes",
        "item_count": "2",
    },
    "tables": {
        "items": [
            {"date": "2026-01-02", "amount": "400.25"},
            {"date": "2026-01-09", "amount": "800.25"},
        ]
    },
    "attachments": ["receipts/receipt-1.pdf", "receipts/receipt-2.pdf"],
}

FIXTURES: dict[str, FixtureDef] = {
    "flat": FixtureDef("flat", "sample-claim", _doc_flat, SPEC_FLAT, FLAT_FILL),
    "xfa": FixtureDef(
        "xfa",
        "xfa-sample",
        _doc_xfa,
        SPEC_XFA,
        {"form": "xfa-sample", "values": {"first": "alpha", "second": "bravo", "third": "charlie"}},
    ),
    "comb": FixtureDef(
        "comb",
        "comb-sample",
        _doc_comb,
        SPEC_COMB,
        {"form": "comb-sample", "values": {"member_id": "AB123456", "note": "short"}},
    ),
    "radio": FixtureDef(
        "radio",
        "radio-sample",
        _doc_radio,
        SPEC_RADIO,
        {"form": "radio-sample", "values": {"pay_method": "card"}},
    ),
    "swapped": FixtureDef(
        "swapped",
        "swapped-sample",
        _doc_swapped,
        SPEC_SWAPPED,
        {"form": "swapped-sample", "values": {"consent": "yes"}},
    ),
    "stride": FixtureDef(
        "stride",
        "stride-sample",
        _doc_stride,
        SPEC_STRIDE,
        {
            "form": "stride-sample",
            "values": {"title": "Stride test"},
            "tables": {"lines": [{"code": "A1", "fee": "50.00"}, {"code": "B2", "fee": "7.50"}]},
        },
    ),
    "zero": FixtureDef(
        "zero",
        "zero-sample",
        _doc_zero,
        SPEC_ZERO,
        {"form": "zero-sample", "values": {"title": "Nothing"}},
    ),
    "option": FixtureDef(
        "option",
        "option-sample",
        _doc_option,
        SPEC_OPTION,
        {"form": "option-sample", "values": {"delivery": "pickup"}},
    ),
    "shared": FixtureDef(
        "shared",
        "shared-sample",
        _doc_shared,
        SPEC_SHARED,
        {"form": "shared-sample", "values": {"agree": "no"}},
    ),
}
FIXTURE_NAMES = tuple(FIXTURES)

# What the default flat fill must read back as, keyed by PDF field name.
EXPECTED_FLAT_TEXT: dict[str, str] = {
    "lastName": "Testperson",
    "certNumber": "AB123456",
    "1.taxid.1": "000",
    "1.taxid.2": "11",
    "1.taxid.3": "2222",
    "4.DOB.year": "1990",
    "4.DOB.month": "02",
    "4.DOB.day": "03",
    "5.date": "2026-01-15",
    "3.total_claimed.5": "1,200.50",
    "3.plan_paid": "1000.00",
    "3.balance": "200.50",
    "6.refund.dollars": "12",
    "6.refund.cents": "34",
    "3.item_count": "2",
    "3.item_date.0": "2026-01-02",
    "3.total_claimed.0": "400.25",
    "3.item_date.1": "2026-01-09",
    "3.total_claimed.1": "800.25",
}
FLAT_UNUSED_SLOT_FIELDS = ("3.item_date.2", "3.total_claimed.2")


def build_flat_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("flat"))


def build_xfa_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("xfa"))


def build_comb_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("comb"))


def build_radio_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("radio"))


def build_swapped_checkbox_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("swapped"))


def build_stride_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("stride"))


def build_zero_widget_pdf(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("zero"))


def build_option_pdf_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("option"))


def build_shared_label_span_form(path: str | Path) -> None:
    Path(path).write_bytes(template_bytes("shared"))


@functools.cache
def template_bytes(name: str) -> bytes:
    """Bytes of fixture ``name``; cached so spec hashes match written files."""
    doc = FIXTURES[name].builder()
    try:
        return doc.tobytes()
    finally:
        doc.close()


def template_sha256(name: str) -> str:
    return hashlib.sha256(template_bytes(name)).hexdigest()


def template_filename(name: str) -> str:
    return f"blank_{name}.pdf"


def make_spec(name: str) -> str:
    """Form-spec YAML for fixture ``name`` (template path is relative, hash is real)."""
    text = FIXTURES[name].spec
    return text.replace("@TEMPLATE@", template_filename(name)).replace(
        "@SHA@", template_sha256(name)
    )


def fill_data(name: str, **overrides: Any) -> dict[str, Any]:
    """Default fill for fixture ``name`` as a dict, with overrides applied.

    Keyword overrides replace/add ``values`` entries; a value of ``None`` removes
    the key. The names ``tables``, ``attachments`` and ``form`` replace those
    top-level sections instead (``None`` removes the section).
    """
    import copy

    data = copy.deepcopy(FIXTURES[name].fill)
    data.setdefault("values", {})
    for key, value in overrides.items():
        if key in ("tables", "attachments", "form"):
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        elif value is None:
            data["values"].pop(key, None)
        else:
            data["values"][key] = value
    return data


def dump_fill(data: dict[str, Any]) -> str:
    import yaml

    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)


def make_fill(name: str, **overrides: Any) -> str:
    """Fill-file YAML for fixture ``name``; every scalar is dumped quoted when YAML 1.1 would type it."""
    return dump_fill(fill_data(name, **overrides))


def _pin_image_name(doc: Any, page: Any) -> None:
    """Rename the page's image resource to a fixed name.

    PyMuPDF names each inserted image ``fzImg-<per-process base>-<global
    counter>``, so two otherwise identical pages get different content streams.
    The fixture promises identical streams across tags, so pin the name.
    """
    name = page.get_images()[0][7]
    fixed = "fzImgFixed"
    for contents in page.get_contents():
        doc.update_stream(
            contents, doc.xref_stream(contents).replace(name.encode(), fixed.encode())
        )
    kind, value = doc.xref_get_key(page.xref, "Resources")
    holder = int(value.split()[0]) if kind == "xref" else page.xref
    doc.update_object(holder, doc.xref_object(holder).replace(name, fixed))


def make_attachment(path: str | Path, pages: int = 1, tag: str = "a", image: bool = False) -> Path:
    """Write a PDF attachment. ``image=True`` makes image-only pages.

    Image pages hold one image XObject each, with pixels derived from ``tag``
    and the page number, and an identical page size and content stream across
    tags: only the XObject differs.
    """
    import pymupdf

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for number in range(1, pages + 1):
        page = doc.new_page(width=200, height=200)
        if image:
            digest = hashlib.sha256(f"{tag}:{number}".encode()).digest()
            samples = (digest * 24)[: 16 * 16 * 3]
            pix = pymupdf.Pixmap(pymupdf.csRGB, 16, 16, samples, False)
            page.insert_image(pymupdf.Rect(20, 20, 180, 180), pixmap=pix)
            _pin_image_name(doc, page)
        else:
            page.insert_text((24, 60), f"attachment {tag} page {number}", fontsize=11)
    doc.save(str(out))
    doc.close()
    return out


@dataclass
class Fixture:
    """Files written by :func:`write_fixture`."""

    name: str
    form: str
    root: Path
    pdf: Path
    spec: Path
    fill: Path
    attachments: list[Path] = field(default_factory=list)

    def out(self, filename: str = "out.pdf") -> Path:
        return self.root / filename


def write_fixture(
    directory: str | Path,
    name: str,
    *,
    spec_text: str | None = None,
    fill: dict[str, Any] | None = None,
    image_attachments: bool = False,
    **overrides: Any,
) -> Fixture:
    """Write template, spec, fill (and attachments for ``flat``) under ``directory``."""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    definition = FIXTURES[name]
    pdf = root / template_filename(name)
    pdf.write_bytes(template_bytes(name))
    spec = root / f"{definition.form}.yaml"
    spec.write_text(spec_text if spec_text is not None else make_spec(name), encoding="utf-8")
    data = fill if fill is not None else fill_data(name, **overrides)
    fill_path = root / f"{definition.form}.fill.yaml"
    fill_path.write_text(dump_fill(data), encoding="utf-8")
    attachments = [
        make_attachment(root / rel, tag=chr(ord("a") + i), image=image_attachments)
        for i, rel in enumerate(data.get("attachments") or [])
        if isinstance(rel, str)
    ]
    return Fixture(name, definition.form, root, pdf, spec, fill_path, attachments)


# ---------------------------------------------------------------------------
# read-back helpers used by the tests (structure/values read with PyMuPDF)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WidgetRead:
    name: str
    xref: int
    page: int
    rect: tuple[float, float, float, float]
    type: str
    value: str
    state: str


def read_widgets(path: str | Path) -> list[WidgetRead]:
    """Every widget with its raw text value (/V) or button state (/AS)."""
    import pymupdf

    out: list[WidgetRead] = []
    with pymupdf.open(str(path)) as doc:
        for page in doc:
            for widget in page.widgets() or []:
                is_button = widget.field_type_string in ("CheckBox", "RadioButton")
                state = doc.xref_get_key(widget.xref, "AS")[1].lstrip("/") if is_button else ""
                value = (
                    ""
                    if widget.field_type_string in ("CheckBox", "RadioButton", "Button")
                    else str(widget.field_value or "")
                )
                r = widget.rect
                out.append(
                    WidgetRead(
                        widget.field_name,
                        widget.xref,
                        page.number + 1,
                        (r.x0, r.y0, r.x1, r.y1),
                        widget.field_type_string,
                        value,
                        state,
                    )
                )
    return out


def text_values(path: str | Path) -> dict[str, str]:
    """Field name -> /V for every text widget."""
    return {w.name: w.value for w in read_widgets(path) if w.type == "Text"}


def widget_near_word(path: str | Path, word: str, *, page_no: int = 1) -> WidgetRead:
    """The button widget whose rect is nearest to the printed ``word``."""
    import pymupdf

    with pymupdf.open(str(path)) as doc:
        words = [w for w in doc[page_no - 1].get_text("words") if w[4] == word]
    if not words:
        raise AssertionError(f"word {word!r} not printed on page {page_no}")
    wx, wy = (words[0][0] + words[0][2]) / 2, (words[0][1] + words[0][3]) / 2

    def distance(w: WidgetRead) -> float:
        cx, cy = (w.rect[0] + w.rect[2]) / 2, (w.rect[1] + w.rect[3]) / 2
        return (cx - wx) ** 2 + (cy - wy) ** 2

    buttons = [
        w for w in read_widgets(path) if w.page == page_no and w.type in ("CheckBox", "RadioButton")
    ]
    return min(buttons, key=distance)


def page_hashes(path: str | Path) -> list[str]:
    """sha256 of each page's decoded content stream (test-side, XObjects not included)."""
    import pymupdf

    with pymupdf.open(str(path)) as doc:
        return [hashlib.sha256(page.read_contents()).hexdigest() for page in doc]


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


def rewrite_template(fx: Fixture, mutate: Any) -> None:
    """Apply ``mutate(doc)`` to the fixture's blank template and re-point its spec hash at the new bytes."""
    import pymupdf

    old = hashlib.sha256(fx.pdf.read_bytes()).hexdigest()
    doc = pymupdf.open(str(fx.pdf))
    mutate(doc)
    doc.saveIncr()
    doc.close()
    new = hashlib.sha256(fx.pdf.read_bytes()).hexdigest()
    text = fx.spec.read_text(encoding="utf-8")
    if old not in text:
        raise AssertionError("template hash missing from spec")
    fx.spec.write_text(text.replace(old, new), encoding="utf-8")


def cap_text_maxlen(name: str, limit: int) -> Any:
    """``mutate(doc)`` that gives the text widget ``name`` a /MaxLen of ``limit``."""

    def mutate(doc: Any) -> None:
        # widget.update() leaves /MaxLen unwritten on a non-comb field, so set the key.
        for page in doc:
            for widget in page.widgets():
                if widget.field_name == name:
                    doc.xref_set_key(widget.xref, "MaxLen", str(limit))

    return mutate


def copy_pair(src: str | Path, dst: str | Path) -> Path:
    """Copy a PDF together with its ``.forms.json`` sidecar."""
    import shutil

    shutil.copyfile(src, dst)
    shutil.copyfile(f"{src}.forms.json", f"{dst}.forms.json")
    return Path(dst)


def mutated_copy(src: str | Path, dst: str | Path, mutate: Any, *, rewrite: bool = False) -> Path:
    """Copy a PDF+sidecar pair to ``dst``, apply ``mutate(doc)`` to the copy and re-pair the sidecar hash.

    The sidecar's ``pdf_sha256`` is refreshed so the defect under test is the only thing wrong
    (otherwise every case would just report a mismatched pair). ``rewrite=True`` does a full save
    (``garbage=0``, object numbers kept) for page-tree changes; the default is an incremental save.
    """
    import os

    import pymupdf

    copy_pair(src, dst)
    doc = pymupdf.open(str(dst))
    mutate(doc)
    if rewrite:
        tmp = f"{dst}.rewrite"
        doc.save(tmp, garbage=0)
        doc.close()
        os.replace(tmp, dst)
    else:
        doc.saveIncr()
        doc.close()
    refresh_sidecar_hash(dst)
    return Path(dst)


def widget_xref(path: str | Path, name: str, index: int = 0) -> int:
    """xref of the ``index``-th widget called ``name``."""
    return [w.xref for w in read_widgets(path) if w.name == name][index]


def patch_used(user: str, name: str, defined_in: str, **kwargs: Any) -> Any:
    """``mock.patch`` for ``name`` where it is USED: in ``user`` if that module bound it, else where defined.

    The engine may import a collaborator at module level (so the name lives in the user module) or lazily
    inside a function (so the defining module is the one looked up at call time). Patching the wrong one is
    a silent no-op, so pick by what the user module actually holds.
    """
    import importlib
    import unittest.mock as mock

    holder = importlib.import_module(user)
    target = user if hasattr(holder, name) else defined_in
    return mock.patch(f"{target}.{name}", **kwargs)


def sentinel(n: int) -> str:
    """A unique 8-char alphanumeric value (valid as a comb id) that cannot occur in report text."""
    return f"{SENTINEL_PREFIX}k{n:02d}"


def leaked(text: str, sentinels: list[str], window: int = 4) -> list[str]:
    """Every sentinel (or 4+ char fragment of one) found in ``text``."""
    hits = []
    for s in sentinels:
        for i in range(len(s) - window + 1):
            if s[i : i + window] in text:
                hits.append(s[i : i + window])
                break
    return hits


# ---------------------------------------------------------------------------
# CLI/test harness
# ---------------------------------------------------------------------------


@dataclass
class CliResult:
    """Outcome of one in-process ``forms`` invocation."""

    rc: int
    out: str
    err: str

    def json(self) -> dict[str, Any]:
        return json.loads(self.out)

    def findings(self) -> list[dict[str, str]]:
        return list(self.json()["findings"])

    def codes(self) -> list[str]:
        return [f["code"] for f in self.findings()]

    def find(self, code: str) -> list[dict[str, str]]:
        return [f for f in self.findings() if f["code"] == code]


def _exit_code(code: object) -> int:
    """SystemExit.code as a process exit status (None is success, a message is failure)."""
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


def run_forms(*argv: str) -> CliResult:
    """Invoke ``forms.cli.main`` in-process; capture streams and the exit code."""
    from forms.cli import main

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = main(list(argv))
        except SystemExit as exc:  # NOSONAR S5754 - observing the exit code is the point
            rc = _exit_code(exc.code)
    return CliResult(int(rc or 0), out.getvalue(), err.getvalue())


ZERO_SHA = "0" * 64


def mini(fields: str, extra: str = "", match: str = "full") -> str:
    """A minimal spec around ``fields`` (YAML text, indented under ``fields:``)."""
    match_line = "" if match == "full" else f"match: {match}\n"
    return (
        f"form: mini\ntemplate: {{path: t.pdf, sha256: {ZERO_SHA}}}\n{match_line}"
        f"fields:\n{fields}\n{extra}"
    )


def swap(text: str, old: str, new: str) -> str:
    """str.replace that refuses to silently do nothing."""
    if old not in text:
        raise AssertionError(f"{old!r} not in spec text")
    return text.replace(old, new, 1)


class FormsCase(unittest.TestCase):
    """Base case: private temp dir plus fixture/CLI helpers."""

    def setUp(self) -> None:
        import tempfile

        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = self._tmp.name

    def fixture(self, name: str, subdir: str | None = None, **kwargs: Any) -> Fixture:
        return write_fixture(Path(self.tmpdir) / (subdir or name), name, **kwargs)

    def validate(self, fx: Fixture, *extra: str) -> CliResult:
        return run_forms(
            "validate", str(fx.fill), "--spec", str(fx.spec), "--format", "json", *extra
        )

    def build(self, fx: Fixture, *extra: str, out: Path | None = None) -> CliResult:
        target = out or fx.out()
        return run_forms(
            "build",
            str(fx.fill),
            "--spec",
            str(fx.spec),
            "--out",
            str(target),
            "--format",
            "json",
            *extra,
        )

    def preflight(self, fx: Fixture, *extra: str) -> CliResult:
        return run_forms("preflight", str(fx.spec), "--format", "json", *extra)

    def post(self, fx: Fixture, pdf: Path | None = None, *extra: str) -> CliResult:
        return run_forms(
            "validate",
            str(fx.fill),
            str(pdf or fx.out()),
            "--spec",
            str(fx.spec),
            "--format",
            "json",
            *extra,
        )


def refresh_sidecar_hash(pdf: str | Path) -> None:
    """Re-pair ``<pdf>.forms.json`` with the PDF's current bytes (used after a deliberate defect)."""
    sidecar = Path(f"{pdf}.forms.json")
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    data["pdf_sha256"] = hashlib.sha256(Path(pdf).read_bytes()).hexdigest()
    sidecar.write_text(json.dumps(data), encoding="utf-8")


# ---------------------------------------------------------------------------
# __main__: write every fixture for the verify stage
# ---------------------------------------------------------------------------


def write_all(out_dir: str | Path) -> list[Fixture]:
    """Write every fixture under ``out_dir/<name>/`` (flat also gets an image-attachment variant)."""
    root = Path(out_dir)
    written = [write_fixture(root / name, name) for name in FIXTURE_NAMES]
    written.append(write_fixture(root / "flat-image", "flat", image_attachments=True))
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write synthetic forms fixtures")
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)
    out_dir = args.out_dir
    if out_dir is None:
        from core.paths import output_dir

        out_dir = str(Path(output_dir("forms")) / "fixtures")
    for fx in write_all(out_dir):
        print(f"{fx.name}: pdf={fx.pdf} spec={fx.spec} fill={fx.fill}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
