"""Fixture builders: template bytes, spec/fill text, attachments, write_fixture, and the ``-m`` writer.

Synthetic AcroForm fixtures for the forms domain.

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

Run ``./bin/py -m tests.forms_tests.fixtures_build --out-dir DIR`` to write every
fixture (template, spec, fill, attachments) under ``DIR/<name>/``.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.forms_tests.fixtures_defs import (
    FIXTURE_NAMES,
    FIXTURES,
)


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
