"""xref-safe AcroForm writes, and the plan of what to write for a fill.

Writes apply by xref, never by name, through ``core.pdf_forms``. ``/DA`` is a
parenthesized PDF string, ``/V`` is escaped, and ``/AP`` is set to null so
viewers regenerate appearances (the AcroForm gets ``/NeedAppearances true``).
``widget.update()`` is never called here: ``xref_set_key`` invalidates live
widget objects, and ``update()`` on a stale one writes its Python-side value
and font back over ``/V`` and ``/DA``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from core.pdf_forms import pdf_string, set_checkbox_xref, set_text_xref

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

    from .fillfile import FillFile
    from .inspect import FieldInfo
    from .labels import ChoiceBinding
    from .names import ChoiceSlot, Resolution, Resolved

_XFA_NULL = re.compile(r"/XFA\s+null(?=[\s/>\]]|$)")


@dataclass(frozen=True)
class WriteOp:
    """One widget write. Applies by xref, never by name."""

    xref: int
    kind: Literal["text", "checkbox"]
    text: str | None = None
    font: int = 9
    state: str | None = None


@dataclass(frozen=True)
class PlannedWrite:
    """A WriteOp with the report key and template widget it came from."""

    key: str
    info: FieldInfo
    op: WriteOp
    clear: bool


@dataclass(frozen=True)
class SkippedWrite:
    """A value key that could not be planned: its field kind and an enum-word reason."""

    key: str
    kind: str
    reason: str


@dataclass
class WritePlan:
    """Every widget write for one fill, plus value keys that could not be planned."""

    writes: list[PlannedWrite]
    skipped: list[SkippedWrite]


def _parent_field(doc: pymupdf.Document, xref: int) -> int | None:
    """The field dictionary holding /V when the widget is a kid without /T."""
    if doc.xref_get_key(xref, "T")[0] != "null":
        return None
    kind, value = doc.xref_get_key(xref, "Parent")
    if kind != "xref":
        return None
    return int(value.split()[0])


def apply_ops(doc: pymupdf.Document, ops: list[WriteOp]) -> int:
    """Apply text and checkbox writes by xref; returns widgets written.

    A widget that is a kid of a separate field dictionary (no /T of its own)
    also gets the field's /V, so viewers that read the field rather than the
    widget see the same value.
    """
    button_fields: dict[int, str | None] = {}
    for op in ops:
        parent = _parent_field(doc, op.xref)
        if op.kind == "text":
            text = op.text or ""
            set_text_xref(doc, op.xref, text, op.font)
            if parent is not None:
                doc.xref_set_key(parent, "V", pdf_string(text))
            continue
        set_checkbox_xref(doc, op.xref, op.state)
        if parent is not None and (op.state or parent not in button_fields):
            button_fields[parent] = op.state
    for parent, state in button_fields.items():
        doc.xref_set_key(parent, "V", f"/{state or 'Off'}")
    return len(ops)


def prepare_acroform(doc: pymupdf.Document) -> bool:
    """Set /NeedAppearances true and remove /XFA; True when /XFA was removed."""
    cat = doc.pdf_catalog()
    if cat <= 0 or doc.xref_get_key(cat, "AcroForm")[0] == "null":
        return False
    kind, value = doc.xref_get_key(cat, "AcroForm")
    target = int(value.split()[0]) if kind == "xref" else cat
    prefix = "" if kind == "xref" else "AcroForm/"
    doc.xref_set_key(target, prefix + "NeedAppearances", "true")
    if doc.xref_get_key(target, prefix + "XFA")[0] == "null":
        return False
    doc.xref_set_key(target, prefix + "XFA", "null")
    # Setting a key to null leaves "/XFA null" in the dictionary; drop the
    # token so the key is absent, not merely null.
    source = doc.xref_object(target, compressed=True)
    doc.update_object(target, _XFA_NULL.sub("", source, count=1))
    return True


def _raw(fill: FillFile, table: str | None, row: int | None, name: str) -> object:
    if table is None:
        return fill.values.get(name)
    if row is not None and row < 1:
        raise ValueError(f"table {table}: row index must be 1-based")
    rows = fill.tables.get(table) or []
    if row is None or row > len(rows) or not isinstance(rows[row - 1], dict):
        return None
    return rows[row - 1].get(name)


def _plan_text(plan: WritePlan, items: list[Resolved], raw: object) -> None:
    from .formats import FormatError, format_value

    field = items[0].expanded.field
    value_key = items[0].expanded.value_key
    if raw is None or raw == "":
        for item in items:
            op = WriteOp(item.info.xref, "text", "", field.font)
            plan.writes.append(PlannedWrite(item.expanded.key, item.info, op, True))
        return
    if not isinstance(raw, str):
        plan.skipped.append(SkippedWrite(value_key, field.kind, "not_scalar"))
        return
    try:
        parts = dict(format_value(field, raw))
    except FormatError as exc:
        plan.skipped.append(SkippedWrite(value_key, field.kind, exc.reason))
        return
    except ValueError:
        plan.skipped.append(SkippedWrite(value_key, field.kind, "format"))
        return
    for item in items:
        part = item.expanded.part
        if part not in parts:
            plan.skipped.append(SkippedWrite(item.expanded.key, field.kind, "part"))
            continue
        op = WriteOp(item.info.xref, "text", parts[part], field.font)
        plan.writes.append(PlannedWrite(item.expanded.key, item.info, op, False))


def _chosen_option(field_kind: str, raw: object) -> tuple[str | None, str | None]:
    """(option key to tick or None, failure reason). The reason is None when ``raw`` is usable."""
    if raw is None or raw == "":
        return None, None
    if not isinstance(raw, str):
        return None, "not_scalar"
    if field_kind == "checkbox":
        from .formats import parse_bool

        try:
            return ("true" if parse_bool(raw) else None), None
        except ValueError:  # FormatError subclasses ValueError
            return None, "format"
    return raw, None


def _plan_choice(
    plan: WritePlan, slot: ChoiceSlot, raw: object, by_option: dict[str, ChoiceBinding]
) -> None:
    """Tick the bound widget of the chosen option; clear every other slot widget."""
    option, reason = _chosen_option(slot.field.kind, raw)
    target: ChoiceBinding | None = None
    if reason is None and option is not None:
        key = f"{slot.key}.{option}" if slot.field.kind == "choice" else slot.key
        target = by_option.get(key)
        if not (target is not None and target.info is not None and bool(target.state)):
            reason = "option"
    if reason is not None:
        plan.skipped.append(SkippedWrite(slot.key, slot.field.kind, reason))
        return
    ticked = target.info.xref if target is not None and target.info is not None else None
    for info in slot.widgets():
        state = target.state if target is not None and info.xref == ticked else None
        op = WriteOp(info.xref, "checkbox", state=state)
        plan.writes.append(PlannedWrite(slot.key, info, op, raw is None or raw == ""))


def plan_writes(fill: FillFile, resolution: Resolution, bindings: list[ChoiceBinding]) -> WritePlan:
    """Every write the fill implies: values, cleared missing values, cleared unused slots."""
    from .names import by_key, choice_slots

    plan = WritePlan(writes=[], skipped=[])
    text_groups: dict[str, list[Resolved]] = {}
    first_of: dict[str, Resolved] = {}
    for items in by_key(resolution).values():
        exp = items[0].expanded
        first_of.setdefault(exp.value_key, items[0])
        if exp.field.kind not in ("choice", "checkbox"):
            text_groups.setdefault(exp.value_key, []).extend(items)
    for items in text_groups.values():
        exp = items[0].expanded
        _plan_text(plan, items, _raw(fill, exp.table, exp.row, exp.logical))
    by_option = {b.key: b for b in bindings}
    for slot in choice_slots(resolution):
        exp = first_of[slot.key].expanded
        _plan_choice(plan, slot, _raw(fill, exp.table, exp.row, exp.logical), by_option)
    return plan
