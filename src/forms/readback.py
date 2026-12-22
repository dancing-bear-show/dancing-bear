"""POST validation: a generated PDF against its fill, spec, sidecar and BLANK template.

On-states, labels, label bindings and rects come from the blank template's
FieldInfo keyed by xref: the output's checkboxes have ``/AP null`` and expose
no on-states. Values are compared in memory and never printed.

Codes: E_XREF_DRIFT, E_READBACK, E_CHECKBOX_STATE, E_STALE_VALUE, E_TRUNCATED,
E_TEMPLATE_HASH, E_PAGE_COUNT, E_ATTACHMENT_ORDER, E_SIDECAR, I_POST_FLATTENED.

An inject (overlay) spec has no widgets: its regions are read back by
``inject.verify_overlays`` (E_READBACK for text/comb, E_CHECKBOX_STATE for X marks).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.fileutil import file_sha256

from .attachments import AttachmentRecord, expected_records, page_hash
from .inject import form_page_count, verify_overlays
from .inject_plan import plan_overlays
from .inspect import FieldInfo, list_fields_doc, open_pdf
from .labels import bind_choices
from .names import choice_slots, resolve
from .preflight import fits
from .report import Report
from .sidecar import Sidecar, read_sidecar
from .sidecar import sidecar_path as default_sidecar_path
from .writer import PlannedWrite, plan_writes

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

    from .fillfile import FillFile
    from .spec_model import FormSpec

_BUTTONS = ("checkbox", "radio")


def _widget_value(doc: pymupdf.Document, widget: Any, info: FieldInfo) -> str:
    if info.type in _BUTTONS:
        kind, value = doc.xref_get_key(widget.xref, "AS")
        return value.lstrip("/") if kind == "name" else "Off"
    value = widget.field_value
    return value if isinstance(value, str) else ""


def read_field_values(doc: pymupdf.Document, infos: list[FieldInfo]) -> dict[int, str]:
    """xref -> current text value / checkbox /AS (for in-memory comparison only)."""
    wanted = {info.xref: info for info in infos}
    return {
        widget.xref: _widget_value(doc, widget, wanted[widget.xref])
        for pno in range(doc.page_count)
        for widget in doc[pno].widgets() or []
        if widget.xref in wanted
    }


def _out_font_sizes(doc: pymupdf.Document) -> dict[int, float]:
    sizes: dict[int, float] = {}
    for pno in range(doc.page_count):
        for widget in doc[pno].widgets() or []:
            if widget.text_fontsize:
                sizes[widget.xref] = float(widget.text_fontsize)
    return sizes


def _check_page_selection(report: Report, sc: Sidecar, spec: FormSpec, tdoc_pages: int) -> None:
    """The kept template pages, in order, must be what the spec asks for now (fail-closed if unrecorded)."""
    if sc.template_page_selection is None:
        report.add("error", "E_SIDECAR", "", reason="page_selection_missing")
    elif sc.template_page_selection != (spec.pages or tuple(range(1, tdoc_pages + 1))):
        report.add("error", "E_SIDECAR", "", reason="page_selection")


def _check_pages(report: Report, out: pymupdf.Document, sc: Sidecar, template_pages: int) -> None:
    expected = sc.template_pages + sum(a.pages for a in sc.attachments)
    if out.page_count != expected or sc.template_pages != template_pages:
        report.add(
            "error",
            "E_PAGE_COUNT",
            "",
            actual=out.page_count,
            expected=template_pages + sum(a.pages for a in sc.attachments),
        )


def _check_attachments(report: Report, out: pymupdf.Document, sc: Sidecar, fill: FillFile) -> None:
    paths = fill.attachment_paths()
    try:
        expected = expected_records(paths)
    except (OSError, ValueError, RuntimeError):
        report.add("error", "E_ATTACHMENT_ORDER", "attachments")
        return
    recorded: dict[int, AttachmentRecord] = {a.index: a for a in sc.attachments}
    if len(sc.attachments) != len(expected):
        report.add("error", "E_ATTACHMENT_ORDER", "attachments")
    position = sc.template_pages
    for record in expected:
        field = f"attachments[{record.index}]"
        side = recorded.get(record.index)
        if side is None or side.sha256 != record.sha256 or side.page_sha256 != record.page_sha256:
            report.add("error", "E_ATTACHMENT_ORDER", field, page=0)
        for offset, want in enumerate(record.page_sha256):
            pno = position + offset
            if pno >= out.page_count or page_hash(out[pno]) != want:
                report.add("error", "E_ATTACHMENT_ORDER", field, page=offset + 1)
        position += record.pages


def _check_flattened(report: Report, out: pymupdf.Document, template_pages: int) -> None:
    report.add("info", "I_POST_FLATTENED", "")
    for pno in range(min(template_pages, out.page_count)):
        for widget in out[pno].widgets() or []:
            report.add("error", "E_READBACK", widget.field_name or "", pdf=widget.field_name or "")


def _check_write(report: Report, planned: PlannedWrite, actual: str, font: float) -> None:
    op = planned.op
    name = planned.info.name
    if op.kind == "checkbox":
        want = op.state or "Off"
        if op.state is not None and not planned.info.on_states:
            report.add("error", "E_CHECKBOX_STATE", planned.key, pdf=name)
        elif actual != want:
            code = "E_STALE_VALUE" if planned.clear else "E_CHECKBOX_STATE"
            report.add("error", code, planned.key, pdf=name)
        return
    want_text = op.text or ""
    if actual != want_text:
        code = "E_STALE_VALUE" if planned.clear else "E_READBACK"
        report.add("error", code, planned.key, pdf=name)
        return
    if not fits(actual, planned.info, font):
        report.add(
            "error",
            "E_TRUNCATED",
            planned.key,
            pdf=name,
            width=round(planned.info.width, 1),
            font=op.font,
        )


def _check_xref_drift(
    report: Report, template_fields: list[FieldInfo], out: pymupdf.Document
) -> None:
    out_by_xref = {info.xref: info for info in list_fields_doc(out)}
    for info in template_fields:
        got = out_by_xref.get(info.xref)
        if got is None or got.name != info.name:
            report.add("error", "E_XREF_DRIFT", info.name, xref=info.xref)


def _check_planned(
    report: Report, writes: list[PlannedWrite], values: dict[int, str], sizes: dict[int, float]
) -> None:
    for planned in writes:
        if planned.info.xref not in values:
            continue
        # fit is judged at the larger of the spec font and the font the output actually carries
        font = max(sizes.get(planned.info.xref, 0.0), float(planned.op.font))
        _check_write(report, planned, values[planned.info.xref], font)


def _check_unmapped(
    report: Report,
    unmapped: list[FieldInfo],
    values: dict[int, str],
    template_values: dict[int, str],
) -> None:
    """Widgets the spec does not map must hold what the blank template holds (a default stays)."""
    for info in unmapped:
        actual = values.get(info.xref)
        if actual is None:
            continue
        empty = actual == "Off" if info.type in _BUTTONS else actual == ""
        if not empty and actual != template_values.get(info.xref):
            report.add("error", "E_STALE_VALUE", info.name, pdf=info.name)


def _check_widgets(
    report: Report,
    spec: FormSpec,
    fill: FillFile,
    tdoc: pymupdf.Document,
    template_fields: list[FieldInfo],
    out: pymupdf.Document,
) -> None:
    _check_xref_drift(report, template_fields, out)
    resolution = resolve(spec, template_fields)
    bindings, _label_findings = bind_choices(tdoc, choice_slots(resolution))
    plan = plan_writes(fill, resolution, bindings)
    for skipped in plan.skipped:
        report.add("error", "E_READBACK", skipped.key)
    planned_infos = [p.info for p in plan.writes]
    values = read_field_values(out, planned_infos + resolution.unmapped)
    sizes = _out_font_sizes(out)
    _check_planned(report, plan.writes, values, sizes)
    template_values = read_field_values(tdoc, resolution.unmapped)
    _check_unmapped(report, resolution.unmapped, values, template_values)
    report.checked += len(plan.writes) + len(resolution.unmapped)


def _check_overlays(
    report: Report, spec: FormSpec, fill: FillFile, tdoc: pymupdf.Document, out: pymupdf.Document
) -> None:
    """Re-plan the overlays from the fill and compare each region of ``out`` with the plan."""
    replan = Report("validate")
    overlays = plan_overlays(spec, fill, replan)
    for finding in replan.errors():
        report.add("error", "E_READBACK", finding.field)
    verify_overlays(report, spec, overlays, tdoc, out)


def validate_post(
    spec: FormSpec,
    fill: FillFile,
    pdf_path: str,
    *,
    sidecar_path: str | None = None,
    template_fields: list[FieldInfo] | None = None,
    template_path: str | None = None,
) -> Report:
    """spec.md E.validate POST. Values compared in memory, never printed."""
    report = Report("validate", accepted=spec.accept_warnings)
    try:
        sc = read_sidecar(sidecar_path or default_sidecar_path(pdf_path))
    except FileNotFoundError:
        report.add("error", "E_SIDECAR", "", reason="missing")
        return report
    except (OSError, ValueError):
        report.add("error", "E_SIDECAR", "", reason="unparseable")
        return report
    if file_sha256(pdf_path) != sc.pdf_sha256:
        report.add("error", "E_SIDECAR", "", reason="pdf_sha256")
    if sc.template_sha256 != spec.template_sha256.casefold():
        report.add("error", "E_TEMPLATE_HASH", "", change="sidecar")
    try:
        tdoc = open_pdf(template_path or spec.template_abspath())
    except (OSError, ValueError):
        report.add("error", "E_TEMPLATE", "")
        return report
    out = open_pdf(pdf_path)
    try:
        fields = template_fields if template_fields is not None else list_fields_doc(tdoc)
        _check_pages(report, out, sc, form_page_count(spec, tdoc.page_count))
        _check_attachments(report, out, sc, fill)
        if spec.is_overlay:
            _check_page_selection(report, sc, spec, tdoc.page_count)
            _check_overlays(report, spec, fill, tdoc, out)
            if sc.flattened:
                _check_flattened(report, out, sc.template_pages)
        elif sc.flattened:
            _check_flattened(report, out, sc.template_pages)
        else:
            _check_widgets(report, spec, fill, tdoc, fields, out)
    finally:
        out.close()
        tdoc.close()
    return report
