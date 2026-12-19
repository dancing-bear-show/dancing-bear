"""Read-back and mutation helpers: widget reads, PDF rewrites, sidecar re-pairing.

Synthetic AcroForm fixtures for the forms domain.

Every PDF, name, label and value here is invented. PDFs are built with
PyMuPDF (imported lazily inside functions) so importing this module is free.

"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.forms_tests.fixtures_build import (
    Fixture,
)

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


def refresh_sidecar_hash(pdf: str | Path) -> None:
    """Re-pair ``<pdf>.forms.json`` with the PDF's current bytes (used after a deliberate defect)."""
    sidecar = Path(f"{pdf}.forms.json")
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    data["pdf_sha256"] = hashlib.sha256(Path(pdf).read_bytes()).hexdigest()
    sidecar.write_text(json.dumps(data), encoding="utf-8")
