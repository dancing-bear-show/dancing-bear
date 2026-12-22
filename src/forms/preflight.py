"""Preflight: check a form spec against its BLANK template. Pure read.

Codes: E_TEMPLATE, E_NO_WIDGETS, E_INJECT_TARGET, E_UNRESOLVED, E_KIND_MISMATCH, E_OVERFLOW,
W_UNMAPPED, W_NO_LABEL, E_LABEL_NOT_FOUND, E_LABEL_AMBIGUOUS, W_NO_MAX_LEN,
E_TEMPLATE_HASH, I_LABEL_MAP, W_XFA. Findings carry names only.
"""

from __future__ import annotations

from dataclasses import replace
from typing import cast

from core.fileutil import file_sha256

from .formats import worst_case
from .inject import check_targets
from .inspect import FieldInfo, has_xfa, list_fields_doc, open_pdf
from .labels import bind_choices
from .names import Resolution, Resolved, choice_slots, resolve
from .report import Report
from .spec_model import FieldSpec, FormSpec
from .textmetrics import text_width

PADDING = 2.0  # internal padding, pt per side
_TEXT_KINDS = frozenset({"text", "money", "integer", "date", "date-split", "split"})
_TEXT_WIDGETS = frozenset({"text", "combobox"})
_BUTTON_WIDGETS = frozenset({"checkbox", "radio"})


def fits(text: str, info: FieldInfo, font_size: float) -> bool:
    """True when ``text`` fits ``info`` at ``font_size`` (comb: length and cell width)."""
    if not text:
        return True
    if info.max_len is not None and len(text) > info.max_len:
        return False
    if info.comb and info.max_len:
        cell = info.width / info.max_len
        return all(text_width(ch, font_size) <= cell for ch in set(text))
    return text_width(text, font_size) <= info.width - 2 * PADDING


def _kind_ok(field: FieldSpec, info: FieldInfo) -> bool:
    if field.kind in _TEXT_KINDS:
        return info.type in _TEXT_WIDGETS
    if field.kind == "comb":
        return info.type == "text" and info.comb and info.max_len == field.length
    if field.kind == "checkbox":
        return info.type == "checkbox"
    return info.type in _BUTTON_WIDGETS


def _check_kinds(report: Report, resolution: Resolution) -> set[str]:
    """E_KIND_MISMATCH per resolved entry; returns the names found retyped."""
    retyped: set[str] = set()
    groups: dict[str, list[Resolved]] = {}
    for item in resolution.resolved:
        field = item.expanded.field
        if field.kind == "choice":
            groups.setdefault(item.expanded.value_key, []).append(item)
        if not _kind_ok(field, item.info):
            retyped.add(item.info.name)
            report.add(
                "error",
                "E_KIND_MISMATCH",
                item.expanded.key,
                pdf=item.info.name,
                kind=field.kind,
                widget_type=item.info.type,
            )
    for value_key, items in groups.items():
        types = {i.info.type for i in items}
        xrefs = [i.info.xref for i in items]
        per_option = any(i.expanded.option is not None for i in items)
        mixed = len(types) > 1 and not per_option
        if mixed or len(set(xrefs)) != len(xrefs) or any(not i.info.on_states for i in items):
            report.add(
                "error",
                "E_KIND_MISMATCH",
                value_key,
                pdf=items[0].info.name,
                kind="choice",
                widget_type="/".join(sorted(types)),
            )
    return retyped


def _line_fits(text: str, width: float, font: float) -> bool:
    """True when ``text`` fits one padded single-line widget ``width`` pt wide."""
    return text_width(text, font) <= width - 2 * PADDING


def max_fitting_len(field: FieldSpec, width: float, limit: int | None = None) -> int:
    """Largest max_len whose worst-case text fits a ``width`` pt widget at ``field.font``.

    Uses the same worst-case text and fit test as the E_OVERFLOW check; 0 when
    even one character does not fit. ``limit`` is the widget's own /MaxLen,
    which caps the result: build refuses any value longer than it.
    """

    def fits_n(n: int) -> bool:
        text = worst_case(cast(FieldSpec, replace(field, max_len=n)))[0][1]
        return _line_fits(text, width, field.font)

    n = max(1, int((width - 2 * PADDING) / max(text_width("W", field.font), 1e-6)))
    while n > 0 and not fits_n(n):
        n -= 1
    while fits_n(n + 1):
        n += 1
    return n if limit is None else min(n, limit)


def _worst_fits(item: Resolved, worst: list[tuple[str | None, str]]) -> bool:
    """True when the worst-case text for ``item``'s part fits its widget."""
    field = item.expanded.field
    texts = dict(worst)
    text = texts.get(item.expanded.part, texts.get(None, ""))
    if field.kind == "comb":
        cell = item.info.width / (field.length or 1)
        return all(text_width(ch, field.font) <= cell for ch in set(text or "W"))
    if item.info.max_len is not None and len(text) > item.info.max_len:
        return False
    return _line_fits(text, item.info.width, field.font)


def _warn_no_max_len(report: Report, item: Resolved, seen: set[str]) -> None:
    """W_NO_MAX_LEN once per spec field (table rows share one key)."""
    field = item.expanded.field
    table = item.expanded.table
    spec_key = field.name if table is None else f"{table}.{field.name}"
    if spec_key not in seen:
        seen.add(spec_key)
        report.add("warn", "W_NO_MAX_LEN", spec_key)


def _report_overflow(report: Report, item: Resolved) -> None:
    field = item.expanded.field
    extra = {}
    if field.kind == "text":
        extra["fit"] = max_fitting_len(field, item.info.width, item.info.max_len)
    report.add(
        "error",
        "E_OVERFLOW",
        item.expanded.key,
        pdf=item.info.name,
        width=round(item.info.width, 1),
        font=field.font,
        **extra,
    )


def _check_overflow(report: Report, resolution: Resolution) -> None:
    no_max_len: set[str] = set()
    for item in resolution.resolved:
        field = item.expanded.field
        if field.kind in ("choice", "checkbox"):
            continue
        worst = worst_case(field)
        if not worst:
            _warn_no_max_len(report, item, no_max_len)
        elif not _worst_fits(item, worst):
            _report_overflow(report, item)


def _drift(report: Report, resolution: Resolution, retyped: set[str]) -> None:
    """Field-level drift diff reported under E_TEMPLATE_HASH."""
    for finding in resolution.findings:
        if finding.code == "E_UNRESOLVED" and dict(finding.params).get("reason") == "missing":
            name = str(dict(finding.params).get("pdf") or finding.field)
            report.add("error", "E_TEMPLATE_HASH", name, change="removed")
    for name in sorted({info.name for info in resolution.unmapped}):
        report.add("error", "E_TEMPLATE_HASH", name, change="added")
    for name in sorted(retyped):
        report.add("error", "E_TEMPLATE_HASH", name, change="retyped")


def preflight(spec: FormSpec, *, strict: bool = False, template_path: str | None = None) -> Report:
    """spec.md E.preflight. ``strict`` is applied by Report.exit_code, not here."""
    del strict  # applied by Report.exit_code
    report = Report("preflight", accepted=spec.accept_warnings)
    path = template_path or spec.template_abspath()
    try:
        doc = open_pdf(path)
        digest = file_sha256(path)
    except (OSError, ValueError):
        report.add("error", "E_TEMPLATE", "")
        return report
    try:
        if spec.is_overlay:
            if has_xfa(doc):
                # The overlay build keeps /XFA, so an XFA-aware viewer would hide the drawings.
                report.add("error", "E_INJECT_TARGET", "template", reason="xfa")
                return report
            check_targets(report, spec, doc)
            if digest != spec.template_sha256.casefold():
                report.add("error", "E_TEMPLATE_HASH", "", change="sha256")
            return report
        fields = list_fields_doc(doc)
        if not fields:
            report.add("error", "E_NO_WIDGETS", "")
            return report
        if has_xfa(doc):
            report.add("warn", "W_XFA", "")
        resolution = resolve(spec, fields)
        report.extend(resolution.findings)
        retyped = _check_kinds(report, resolution)
        _check_overflow(report, resolution)
        for name in sorted({info.name for info in resolution.unmapped}):
            report.add("warn", "W_UNMAPPED", name)
        _bindings, label_findings = bind_choices(doc, choice_slots(resolution))
        report.extend(label_findings)
        if digest != spec.template_sha256.casefold():
            report.add("error", "E_TEMPLATE_HASH", "", change="sha256")
            _drift(report, resolution, retyped)
        report.checked = len(resolution.resolved)
    finally:
        doc.close()
    return report
