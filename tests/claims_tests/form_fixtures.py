"""Synthetic claim-form template, spec and receipts for build-round tests.

Every name, number and value here is invented. The template has a three-slot
claimants table (last/first/relationship/dob/amount), a member id, a money
``total`` and a ``signed`` date, and the spec adds a ``sum`` rule tying the
amount column to the total. The spec is preflight-clean so ``strict`` builds
pass: every text field has ``max_len``.
"""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from typing import Any

from tests.claims_tests.fixtures import ClaimsEnv
from tests.forms_tests.fixtures_build import make_attachment
from tests.forms_tests.fixtures_pdf import PAGE_H, PAGE_W, _add, _caption

FORM_ID = "example-claim"
TEMPLATE_NAME = "blank_example_claim.pdf"
SLOTS = 3

SPEC = """\
form: example-claim
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  member_id: {pdf: member_id, kind: text, max_len: 10, required: true}
  total: {pdf: total, kind: money, decimals: 2, font: 9, required: true}
  signed: {pdf: signed, kind: date, order: ymd, sep: "-", font: 9, required: true}
tables:
  claimants:
    slots: 3
    min_rows: 1
    unused_slots: clear
    row:
      last_name: {pdf: "last_{n}", kind: text, max_len: 12, required: true}
      first_name: {pdf: "first_{n}", kind: text, max_len: 12, required: true}
      relationship: {pdf: "rel_{n}", kind: text, max_len: 7}
      dob: {pdf: "dob_{n}", kind: date, order: ymd, sep: "-", font: 8}
      amount: {pdf: "amount_{n}", kind: money, decimals: 2, font: 8, required: true}
rules:
  - sum: {of: claimants.amount, equals: total}
"""


def _template_doc() -> Any:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    _caption(page, 30, "member id")
    _add(page, "member_id", "text", 150, 30, 120, 16)
    y = 60.0
    for i in range(1, SLOTS + 1):
        _caption(page, y, f"claimant {i}")
        for name, x, w in (
            ("last", 100, 110),
            ("first", 215, 110),
            ("rel", 330, 70),
            ("dob", 405, 70),
            ("amount", 480, 80),
        ):
            _add(page, f"{name}_{i}", "text", x, y, w, 16)
        y += 21
    _caption(page, y, "total")
    _add(page, "total", "text", 480, y, 80, 16)
    y += 21
    _caption(page, y, "signed")
    _add(page, "signed", "text", 150, y, 80, 16)
    return doc


@functools.cache
def template_bytes() -> bytes:
    doc = _template_doc()
    try:
        return doc.tobytes()
    finally:
        doc.close()


def spec_text() -> str:
    sha = hashlib.sha256(template_bytes()).hexdigest()
    return SPEC.replace("@TEMPLATE@", TEMPLATE_NAME).replace("@SHA@", sha)


def write_form(directory: Path) -> Path:
    """Write the template and spec under ``directory``; return the spec path."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / TEMPLATE_NAME).write_bytes(template_bytes())
    spec = directory / f"{FORM_ID}.yaml"
    spec.write_text(spec_text(), encoding="utf-8")
    return spec


def write_receipt(path: Path, pages: int = 1, tag: str = "r") -> Path:
    """A receipt PDF with ``pages`` pages whose text names ``tag``."""
    return make_attachment(path, pages=pages, tag=tag)


def form_row(last: str, first: str, rel: str, dob: str) -> dict[str, str]:
    return {"last_name": last, "first_name": first, "relationship": rel, "dob": dob}


# ------------------------------------------------------------------ build env

FORM_PEOPLE: dict[str, dict[str, Any]] = {
    "Pat": {
        "statement_name": "PAT EXAMPLE",
        "relationship": "Self",
        "form_row": form_row("Example", "Pat", "Self", "1980-01-02"),
    },
    "Sam": {
        "statement_name": "SAM",
        "relationship": "Spouse",
        "form_row": form_row("Example", "Sam", "Spouse", "1982-03-04"),
    },
    "Lee": {
        "statement_name": "LEE",
        "relationship": "Child",
        "form_row": form_row("Example", "Lee", "Child", "2015-05-06"),
    },
}
CLAIM_FORM: dict[str, Any] = {
    "spec": f"forms/{FORM_ID}.yaml",
    "values": {"member_id": "A123"},
    "forms": {"pat_sam": ["Pat", "Sam"], "lee": ["Lee"]},
}
SIGNED = "2026-12-20"


def receipt_entry(**kw: Any) -> dict[str, Any]:
    """A round.yaml receipt (Pat, Chiropractic, $85.00) with overrides."""
    entry: dict[str, Any] = {
        "date": "2026-11-02",
        "person": "Pat",
        "category": "Chiropractic",
        "provider": "Example Clinic",
        "invoice": "1001",
        "amount": "85.00",
        "file": "Receipts/pat-1.pdf",
    }
    entry.update(kw)
    return entry


class BuildEnv(ClaimsEnv):
    """ClaimsEnv with a claim form spec, form rows and round.yaml helpers."""

    def __init__(self, **config_overrides: Any):
        config_overrides.setdefault("people", FORM_PEOPLE)
        config_overrides.setdefault("claim_form", CLAIM_FORM)
        super().__init__(**config_overrides)
        write_form(self.root / "forms")

    def round_dir(self, rnd: int = 1) -> Path:
        return self.root / "data" / f"round-{rnd}"

    def receipt(self, rel: str, *, pages: int = 1, tag: str = "r", rnd: int = 1) -> Path:
        return write_receipt(self.round_dir(rnd) / rel, pages=pages, tag=tag)

    def write_round(
        self, receipts: list[dict[str, Any]], *, rnd: int = 1, signed: str = SIGNED, **top: Any
    ) -> Path:
        import yaml

        doc: dict[str, Any] = {"round": rnd, "signed": signed, **top, "receipts": receipts}
        path = self.round_dir(rnd) / "round.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
        return path


def snapshot(root: Path) -> dict[str, bytes | None]:
    """Relative path -> bytes (None for a directory) for everything under ``root``."""
    return {
        str(p.relative_to(root)): (None if p.is_dir() else p.read_bytes())
        for p in sorted(root.rglob("*"))
    }


def page_texts(path: Path) -> list[str]:
    import pymupdf

    with pymupdf.open(str(path)) as doc:
        return [page.get_text().strip() for page in doc]
