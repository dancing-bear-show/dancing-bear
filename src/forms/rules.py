"""PRE validation (fill vs spec) and the fixed rule vocabulary.

Rules are a closed set: sum, difference, equals, count, required_if. No eval,
no expression strings. Messages name fields and rules, never values.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from decimal import Decimal, localcontext
from typing import Any

from .fillfile import FillFile
from .formats import FormatError, canonical, exact_context, format_value, typed_value
from .inject_plan import plan_overlays
from .report import Finding, Report
from .spec_model import FieldSpec, FormSpec, Rule, did_you_mean, is_logical_name, safe_key

_TOP_LEVEL = ("form", "values", "tables", "attachments")
Number = Decimal | int


def _is_missing(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _display_path(path: str) -> str:
    """'values.x' -> 'x'; 'tables.t[1].c' -> 't[1].c'."""
    for prefix in ("values.", "tables."):
        if path.startswith(prefix):
            return path[len(prefix) :]
    return path


def rule_label(rule: Rule) -> str:
    """Name-only rendering of a rule (operands, never values)."""
    if rule.op == "sum":
        return f"sum({','.join(rule.of)}->{rule.equals})"
    if rule.op == "difference":
        return f"difference({rule.a}-{','.join(rule.minus)}->{rule.equals})"
    if rule.op == "equals":
        return f"equals({rule.a},{rule.b})"
    if rule.op == "count":
        return f"count({','.join(rule.of)}->{rule.equals})"
    return f"required_if({rule.field}<-{rule.when})"


def _controls(
    fields: dict[str, FieldSpec], values: dict[str, object], when: str | None, is_value: str | None
) -> bool:
    """True when the controlling field's value equals ``is_value`` (per-kind comparison)."""
    ctrl = fields.get(when or "")
    raw = values.get(when or "")
    if ctrl is None or not isinstance(raw, str) or _is_missing(raw):
        return False
    try:
        return canonical(ctrl, raw) == is_value
    except FormatError:
        return False


# ------------------------------------------------------------------ PRE


def _check_value(
    report: Report,
    spec_field: FieldSpec,
    label: str,
    values: dict[str, object],
    peers: dict[str, FieldSpec],
) -> None:
    """Required / required_if / parse checks for one field or table cell."""
    report.checked += 1
    raw = values.get(spec_field.name)
    if _is_missing(raw):
        needed = spec_field.required or (
            spec_field.required_if_when is not None
            and _controls(peers, values, spec_field.required_if_when, spec_field.required_if_is)
        )
        if needed:
            report.add("error", "E_MISSING_REQUIRED", label)
        return
    if not isinstance(raw, str):
        report.add("error", "E_BAD_VALUE", label, kind=spec_field.kind, reason="not_scalar")
        return
    try:
        format_value(spec_field, raw)
    except FormatError as exc:
        report.add("error", "E_BAD_VALUE", label, kind=spec_field.kind, reason=exc.reason)


def _check_unknown(
    report: Report, keys: list[str], known: Mapping[str, object] | tuple[str, ...], prefix: str = ""
) -> None:
    names = list(known)
    for key in keys:
        if key not in names:
            # a key that is not name-shaped may be a value that landed in key position
            suggestion = did_you_mean(key, names) if is_logical_name(key) else "none"
            report.add("warn", "W_UNKNOWN_KEY", f"{prefix}{safe_key(key)}", suggestion=suggestion)


def _check_tables(report: Report, spec: FormSpec, fill: FillFile) -> None:
    _check_unknown(report, list(fill.tables), spec.tables)
    for name, table in spec.tables.items():
        rows = fill.tables.get(name, [])
        if len(rows) > table.slots:
            report.add("error", "E_TOO_MANY_ROWS", name, slots=table.slots)
        if len(rows) < table.min_rows:
            report.add("error", "E_MISSING_REQUIRED", name)
        for i, row in enumerate(rows, start=1):
            _check_unknown(report, list(row), table.row, prefix=f"{name}[{i}].")
            for col, col_spec in table.row.items():
                _check_value(report, col_spec, f"{name}[{i}].{col}", row, table.row)


def _check_attachments(report: Report, fill: FillFile) -> None:
    paths = fill.attachment_paths()
    if not paths:
        return
    import pymupdf

    for n, path in enumerate(paths, start=1):
        report.checked += 1
        label = f"attachments[{n}]"
        if not _is_pdf(pymupdf, path):
            report.add("error", "E_ATTACHMENT_MISSING", label)


def _is_pdf(pymupdf: Any, path: str) -> bool:
    if not os.path.isfile(path):
        return False
    try:
        doc = pymupdf.open(path)
    except Exception:  # nosec B110 - any open failure means the attachment is unusable
        return False
    try:
        return bool(doc.is_pdf) and doc.page_count > 0
    finally:
        doc.close()


def validate_pre(spec: FormSpec, fill: FillFile) -> Report:
    """PRE validation of a fill against a spec. Pure apart from reading attachment files."""
    report = Report("validate", accepted=spec.accept_warnings)
    if spec.form != fill.form:
        report.add("error", "E_FORM_MISMATCH", "form")
        return report
    _check_unknown(report, fill.extra_keys, _TOP_LEVEL)
    for path in fill.unquoted:
        report.add("warn", "W_UNQUOTED_VALUE", _display_path(path))
    _check_unknown(report, list(fill.values), {**spec.fields, **spec.inject})
    for name, field_spec in spec.fields.items():
        _check_value(report, field_spec, name, fill.values, spec.fields)
    _check_tables(report, spec, fill)
    report.checked += len(spec.inject)
    plan_overlays(spec, fill, report)
    report.extend(check_rules(spec, fill))
    _check_attachments(report, fill)
    return report


# ------------------------------------------------------------------ rules


def _operand_values(spec: FormSpec, fill: FillFile, operand: str) -> list[Number] | None:
    """Parsed values for a field or table.col operand; [] when missing; None when unparseable."""
    if "." in operand and operand.split(".", 1)[0] in spec.tables:
        table, col = operand.split(".", 1)
        spec_field = spec.tables[table].row[col]
        raws = [row.get(col) for row in fill.tables.get(table, [])]
    else:
        spec_field = spec.fields[operand]
        raws = [fill.values.get(operand)]
    out: list[Number] = []
    for raw in raws:
        if _is_missing(raw):
            continue
        if not isinstance(raw, str):
            return None
        try:
            value = typed_value(spec_field, raw)
        except FormatError:
            return None
        if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
            return None
        out.append(value)
    return out


def _total(spec: FormSpec, fill: FillFile, operands: tuple[str, ...]) -> Number | None:
    total: Number = 0
    with localcontext(exact_context()):
        for operand in operands:
            values = _operand_values(spec, fill, operand)
            if values is None:
                return None
            for value in values:
                total = total + value
    return total


def _target(spec: FormSpec, fill: FillFile, name: str | None) -> list[Number] | None:
    return _operand_values(spec, fill, name or "")


def _eval_sum(spec: FormSpec, fill: FillFile, rule: Rule) -> bool | None:
    target = _target(spec, fill, rule.equals)
    total = _total(spec, fill, rule.of)
    if not target or total is None:
        return None
    return total == target[0]


def _eval_difference(spec: FormSpec, fill: FillFile, rule: Rule) -> bool | None:
    target = _target(spec, fill, rule.equals)
    minuend = _total(spec, fill, (rule.a or "",))
    subtrahend = _total(spec, fill, rule.minus)
    if not target or minuend is None or subtrahend is None:
        return None
    with localcontext(exact_context()):
        return minuend - subtrahend == target[0]


def _eval_equals(spec: FormSpec, fill: FillFile, rule: Rule) -> bool | None:
    a = _typed_single(spec, fill, rule.a or "")
    b = _typed_single(spec, fill, rule.b or "")
    if a is None or b is None:
        return None
    return a == b


def _typed_single(spec: FormSpec, fill: FillFile, name: str) -> object | None:
    raw = fill.values.get(name)
    if not isinstance(raw, str) or _is_missing(raw):
        return None
    try:
        return typed_value(spec.fields[name], raw)
    except FormatError:
        return None


def _eval_count(spec: FormSpec, fill: FillFile, rule: Rule) -> bool | None:
    target = _target(spec, fill, rule.equals)
    if not target:
        return None
    return len(fill.tables.get(rule.of[0], [])) == target[0]


_EVALUATORS = {
    "sum": _eval_sum,
    "difference": _eval_difference,
    "equals": _eval_equals,
    "count": _eval_count,
}


def check_rules(spec: FormSpec, fill: FillFile) -> list[Finding]:
    """Evaluate spec.rules against parsed values. Missing optional operand = 0; missing target skips."""
    report = Report("validate")
    for rule in spec.rules:
        report.checked += 1
        if rule.op == "required_if":
            _check_required_if_rule(report, spec, fill, rule)
            continue
        if _EVALUATORS[rule.op](spec, fill, rule) is False:
            where = rule.equals or rule.a or ""
            report.add("error", "E_RULE", where, rule=rule_label(rule))
    return report.findings


def _check_required_if_rule(report: Report, spec: FormSpec, fill: FillFile, rule: Rule) -> None:
    if not _controls(spec.fields, fill.values, rule.when, rule.is_value):
        return
    if _is_missing(fill.values.get(rule.field or "")):
        report.add("error", "E_MISSING_REQUIRED", rule.field or "")
