"""Widget-less fixture for inject (coordinate overlay) specs.

Three-page template with no AcroForm widgets: page 1 is an instruction page the
spec drops, pages 2 and 3 carry the form. Every name, label and value is invented.
Coordinates are PDF points, top-left origin, in template page numbers.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from tests.forms_tests.fixtures_build import Fixture, dump_fill

FORM_ID = "overlay-sample"
PAGE_W = 612.0
PAGE_H = 792.0

# rects used by the spec below (page 2 unless noted)
NAME_RECT = (150.0, 100.0, 350.0, 116.0)
AGREE_RECT = (150.0, 180.0, 162.0, 192.0)
PLAN_BASIC = (150.0, 220.0, 162.0, 232.0)
PLAN_PLUS = (250.0, 220.0, 262.0, 232.0)
NOTE_RECT = (150.0, 100.0, 350.0, 116.0)  # page 3


def build_template() -> bytes:
    """Three flat pages; printed labels sit left of every target region."""
    import pymupdf

    doc = pymupdf.open()
    for number in (1, 2, 3):
        doc.new_page(width=PAGE_W, height=PAGE_H).insert_text(
            (72, 60), f"Sample overlay form page {number}", fontsize=12
        )
    form = doc[1]
    for y, label in ((112, "Full name"), (152, "Member id"), (190, "Agree"), (230, "Plan")):
        form.insert_text((72, y), label, fontsize=10)
    form.draw_rect(pymupdf.Rect(*AGREE_RECT), color=(0, 0, 0), width=0.5)  # printed box
    for rect in (PLAN_BASIC, PLAN_PLUS):
        form.draw_rect(pymupdf.Rect(*rect), color=(0, 0, 0), width=0.5)
    doc[2].insert_text((72, 112), "Note", fontsize=10)
    try:
        return bytes(doc.tobytes())
    finally:
        doc.close()


SPEC_BODY = """\
pages: [2, 3]
inject:
  full_name:
    kind: text
    page: 2
    rect: {name_rect}
    required: true
  member_id:
    kind: comb
    page: 2
    x: 150
    y0: 140
    y1: 156
    cells: 9
    cell_width: 14
    charset: alnum
  agree:
    kind: checkbox
    page: 2
    rect: {agree_rect}
  plan:
    kind: choice
    page: 2
    options:
      basic: {{rect: {basic_rect}}}
      plus: {{rect: {plus_rect}}}
  note:
    kind: text
    page: 3
    rect: {note_rect}
    font: 10
    min_font: 6
"""


def spec_text(template: str, sha: str, body: str | None = None) -> str:
    head = f"form: {FORM_ID}\ntemplate: {{path: {template}, sha256: {sha}}}\n"
    if body is None:
        body = SPEC_BODY.format(
            name_rect=list(NAME_RECT),
            agree_rect=list(AGREE_RECT),
            basic_rect=list(PLAN_BASIC),
            plus_rect=list(PLAN_PLUS),
            note_rect=list(NOTE_RECT),
        )
    return head + body


DEFAULT_VALUES: dict[str, Any] = {
    "full_name": "Avery Example",
    "member_id": "ZK4821937",
    "agree": "yes",
    "plan": "plus",
    "note": "Second page note",
}


def write_overlay_fixture(
    directory: str | Path,
    *,
    values: dict[str, Any] | None = None,
    body: str | None = None,
    template: bytes | None = None,
) -> Fixture:
    """Write template, spec and fill under ``directory``; ``values`` replaces the default fill values."""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    data = template if template is not None else build_template()
    pdf = root / "blank_overlay.pdf"
    pdf.write_bytes(data)
    spec = root / f"{FORM_ID}.yaml"
    spec.write_text(spec_text(pdf.name, hashlib.sha256(data).hexdigest(), body), encoding="utf-8")
    fill = root / f"{FORM_ID}.fill.yaml"
    fill_values = DEFAULT_VALUES if values is None else values
    fill.write_text(dump_fill({"form": FORM_ID, "values": fill_values}), encoding="utf-8")
    return Fixture("overlay", FORM_ID, root, pdf, spec, fill)
