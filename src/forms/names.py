"""Expand a form spec into concrete pdf field names and bind them to widgets.

Expansion is textual: ``{n}`` ``{i}`` ``{part}`` ``{f}`` and the width forms
``{n:0W}`` ``{i:0W}`` ``{f:0W}``. No regex or glob is ever applied to a
template name. Every expanded name must bind exactly one widget (a choice
whose field-level ``pdf`` names a radio or same-named checkbox group binds
every widget of that one group).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .inspect import FieldInfo
from .report import Finding, Report
from .spec_model import DATE_PARTS, MONEY_SPLIT_PARTS, FieldSpec, FormSpec, MatchMode, TableSpec

_PLACEHOLDER = re.compile(r"\{([a-z]+)(?::0([1-9]))?\}")
_KNOWN = ("n", "i", "part", "f")
_GROUP_KINDS = ("choice",)


@dataclass(frozen=True)
class Expanded:
    """One concrete pdf field name a spec entry expands to."""

    key: str
    logical: str
    table: str | None
    row: int | None
    part: str | None
    option: str | None
    pdf: str
    field: FieldSpec

    @property
    def value_key(self) -> str:
        """Key of the fill value this entry renders ("dob", "items[2].amount")."""
        if self.table is None:
            return self.logical
        return f"{self.table}[{self.row}].{self.logical}"


@dataclass(frozen=True)
class Resolved:
    """An Expanded entry bound to exactly one widget."""

    expanded: Expanded
    info: FieldInfo


@dataclass
class Resolution:
    resolved: list[Resolved]
    findings: list[Finding]
    unmapped: list[FieldInfo]
    ignored: list[FieldInfo]


@dataclass(frozen=True)
class ChoiceOption:
    """One option of a choice/checkbox slot with its candidate widgets."""

    key: str
    option: str
    label: str | None
    on: str | None
    candidates: tuple[FieldInfo, ...]


@dataclass(frozen=True)
class ChoiceSlot:
    """A choice or checkbox value slot (top-level field or one table cell)."""

    key: str
    field: FieldSpec
    options: tuple[ChoiceOption, ...]

    def widgets(self) -> list[FieldInfo]:
        """Every widget of the slot, de-duplicated by xref, in order."""
        seen: dict[int, FieldInfo] = {}
        for opt in self.options:
            for info in opt.candidates:
                seen.setdefault(info.xref, info)
        return list(seen.values())


def expand_pattern(
    pattern: str,
    *,
    n: int | None = None,
    i: int | None = None,
    part: str | None = None,
    f: int | None = None,
    n_omit_first: bool = False,
) -> str:
    """Substitute placeholders; ValueError on unknown/unfilled or a width on {part}."""
    values: dict[str, str | int | None] = {"n": n, "i": i, "f": f, "part": part}
    if n_omit_first and n == 1:
        values["n"] = ""
    out = _PLACEHOLDER.sub(lambda m: _substitute(m.group(1), m.group(2), values), pattern)
    if "{" in out or "}" in out:
        raise ValueError("malformed placeholder")
    return out


def _substitute(name: str, width: str | None, values: dict[str, str | int | None]) -> str:
    """One placeholder: its value, zero-padded for a width form."""
    if name not in _KNOWN:
        raise ValueError(f"unknown placeholder {{{name}}}")
    if name == "part" and width:
        raise ValueError("{part} has no width form")
    value = values[name]
    if value is None:
        raise ValueError(f"unfilled placeholder {{{name}}}")
    if isinstance(value, str):
        return value
    return str(value).zfill(int(width)) if width else str(value)


def _parts_of(field: FieldSpec) -> tuple[str, ...]:
    if field.kind == "date-split":
        return field.parts or DATE_PARTS
    if field.kind == "split":
        return tuple(str(k) for k in range(1, len(field.widths or ()) + 1))
    if field.kind == "money" and field.split == "dollars_cents":
        return MONEY_SPLIT_PARTS
    return ()


@dataclass(frozen=True)
class _Slot:
    table: str | None
    row: int | None
    n: int | None
    i: int | None
    f: int | None
    n_omit_first: bool


def _expand_field(field: FieldSpec, slot: _Slot) -> list[Expanded]:
    base_key = field.name if slot.table is None else f"{slot.table}[{slot.row}].{field.name}"

    def pdf_for(pattern: str, part: str | None = None) -> str:
        return expand_pattern(
            pattern, n=slot.n, i=slot.i, part=part, f=slot.f, n_omit_first=slot.n_omit_first
        )

    def entry(key: str, pdf: str, part: str | None = None, option: str | None = None) -> Expanded:
        return Expanded(
            key=key,
            logical=field.name,
            table=slot.table,
            row=slot.row,
            part=part,
            option=option,
            pdf=pdf,
            field=field,
        )

    pattern = field.pdf
    if field.slot_pdf is not None and slot.i is not None:
        pattern = field.slot_pdf[slot.i]
    if field.kind == "choice" and field.options and not pattern:
        return [
            entry(f"{base_key}.{opt}", pdf_for(spec_opt.pdf or ""), option=opt)
            for opt, spec_opt in field.options.items()
        ]
    parts = _parts_of(field)
    if parts:
        out = []
        for part in parts:
            if field.part_pdf and part in field.part_pdf:
                pdf = pdf_for(field.part_pdf[part])
            else:
                pdf = pdf_for(pattern, part)
            out.append(entry(f"{base_key}.{part}", pdf, part=part))
        return out
    return [entry(base_key, pdf_for(pattern))]


def _expand_table(table: TableSpec) -> list[Expanded]:
    out: list[Expanded] = []
    for idx in range(table.slots):
        for col in table.row.values():
            f_value = None
            if col.base is not None and table.stride is not None:
                f_value = col.base + table.stride * idx
            slot = _Slot(table.name, idx + 1, idx + 1, idx, f_value, table.n_omit_first)
            out.extend(_expand_field(col, slot))
    return out


def expand(spec: FormSpec) -> list[Expanded]:
    """Expand fields, table slots, parts and per-option pdf; deterministic order."""
    out: list[Expanded] = []
    top = _Slot(None, None, None, None, None, False)
    for field in spec.fields.values():
        out.extend(_expand_field(field, top))
    for table in spec.tables.values():
        out.extend(_expand_table(table))
    return out


def match_name(pattern: str, field_name: str, mode: MatchMode) -> bool:
    """full: exact equality. short: the name ends with exactly the pattern's segments."""
    if mode == "full":
        return pattern == field_name
    segs = pattern.split(".")
    parts = field_name.split(".")
    return len(parts) >= len(segs) and parts[-len(segs) :] == segs


def _is_ignored(spec: FormSpec, info: FieldInfo) -> bool:
    if any(info.name.startswith(prefix) for prefix in spec.ignore_prefixes):
        return True
    return any(match_name(name, info.name, spec.match) for name in spec.ignore)


def resolve(spec: FormSpec, fields: list[FieldInfo]) -> Resolution:
    """Bind every Expanded to exactly one widget (or one widget group for a choice)."""
    report = Report("preflight")
    resolved: list[Resolved] = []
    for entry in expand(spec):
        matches = [info for info in fields if match_name(entry.pdf, info.name, spec.match)]
        names = {info.name for info in matches}
        group_ok = entry.field.kind in _GROUP_KINDS and entry.option is None
        if not matches:
            report.add("error", "E_UNRESOLVED", entry.key, pdf=entry.pdf, reason="missing")
        elif len(names) > 1 or (len(matches) > 1 and not group_ok):
            report.add("error", "E_UNRESOLVED", entry.key, pdf=entry.pdf, reason="ambiguous")
        else:
            resolved.extend(Resolved(entry, info) for info in matches)
    mapped = {r.info.xref for r in resolved}
    unmapped: list[FieldInfo] = []
    ignored: list[FieldInfo] = []
    for info in fields:
        if info.xref in mapped:
            continue
        (ignored if _is_ignored(spec, info) else unmapped).append(info)
    return Resolution(
        resolved=resolved, findings=list(report.findings), unmapped=unmapped, ignored=ignored
    )


def by_key(resolution: Resolution) -> dict[str, list[Resolved]]:
    """Expanded key -> its Resolved entries (several only for a choice group)."""
    out: dict[str, list[Resolved]] = {}
    for item in resolution.resolved:
        out.setdefault(item.expanded.key, []).append(item)
    return out


def _checkbox_slot(value_key: str, items: list[Resolved]) -> ChoiceSlot:
    field = items[0].expanded.field
    option = ChoiceOption(
        key=value_key,
        option="true",
        label=field.label,
        on=field.on,
        candidates=tuple(r.info for r in items),
    )
    return ChoiceSlot(value_key, field, (option,))


def _choice_options(value_key: str, field: FieldSpec, items: list[Resolved]) -> list[ChoiceOption]:
    options: list[ChoiceOption] = []
    group = tuple(r.info for r in items if r.expanded.option is None)
    for opt, spec_opt in (field.options or {}).items():
        own = tuple(r.info for r in items if r.expanded.option == opt)
        cands = own if spec_opt.pdf else group
        if not cands:
            continue
        options.append(
            ChoiceOption(
                key=f"{value_key}.{opt}",
                option=opt,
                label=spec_opt.label,
                on=spec_opt.on,
                candidates=cands,
            )
        )
    return options


def choice_slots(resolution: Resolution) -> list[ChoiceSlot]:
    """Every choice/checkbox value slot whose widgets resolved, in expansion order."""
    grouped: dict[str, list[Resolved]] = {}
    for item in resolution.resolved:
        if item.expanded.field.kind in ("choice", "checkbox"):
            grouped.setdefault(item.expanded.value_key, []).append(item)
    slots: list[ChoiceSlot] = []
    for value_key, items in grouped.items():
        field = items[0].expanded.field
        if field.kind == "checkbox":
            slots.append(_checkbox_slot(value_key, items))
        else:
            options = _choice_options(value_key, field, items)
            slots.append(ChoiceSlot(value_key, field, tuple(options)))
    return slots
