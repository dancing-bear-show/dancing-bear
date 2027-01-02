"""Form spec: strict loader, cross-checks, discovery and dumping.

A spec maps logical field names to widgets in one blank AcroForm template. It
holds no fill values; errors carry a code, a path and enum-word reasons only.
"""

from __future__ import annotations

import os
import re
from dataclasses import fields as dc_fields
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from .report import ACCEPTABLE_WARNINGS
from .spec_builders import (
    _build_field,
    _build_rule,
    _build_table,
    _enum,
    _ignore,
)
from .spec_inject_builders import _INJECT_KEYS, _INJECT_REQUIRED, _build_inject
from .spec_model import (
    FORM_ID_RE,
    FieldSpec,
    FormSpec,
    InjectSpec,
    MatchMode,
    Rule,
    SpecError,
    TableSpec,
    spec_error,
)
from .spec_readers import (
    _as_int,
    _as_list,
    _as_mapping,
    _as_str,
    _check_keys,
    _load_yaml_mapping,
    _str_list,
)

_TOP_KEYS = (
    "form",
    "template",
    "match",
    "fields",
    "tables",
    "ignore",
    "rules",
    "inject",
    "pages",
    "accept_warnings",
)
# Minimal valid geometry per kind, only to learn each kind's defaults for dumping.
_REF_GEOMETRY: dict[str, dict[str, Any]] = {
    "text": {"rect": [0, 0, 1, 1]},
    "comb": {"x": 0, "y0": 0, "y1": 1, "cells": 1, "cell_width": 1},
    "checkbox": {"rect": [0, 0, 1, 1]},
    "choice": {"options": {"a": {"rect": [0, 0, 1, 1]}}},
}
_SHA_RE = re.compile(r"[0-9a-fA-F]{64}")


def _build_pages(raw: Any) -> tuple[int, ...]:
    """1-based template page numbers to keep, in output order; unique."""
    pages = tuple(
        _as_int(v, f"pages[{i}]", minimum=1) for i, v in enumerate(_as_list(raw, "pages"))
    )
    if len(set(pages)) != len(pages):
        raise spec_error("pages", "duplicate_page")
    return pages


def _build_overlay(
    data: dict[str, Any], has_widget_fields: bool
) -> tuple[dict[str, InjectSpec], tuple[int, ...]]:
    """The ``inject:`` entries and ``pages:`` list; an overlay spec cannot also map widgets."""
    inject = {
        name: _build_inject(name, body, f"inject.{name}")
        for name, body in _as_mapping(data.get("inject"), "inject").items()
    }
    pages = _build_pages(data.get("pages"))
    if (inject or pages) and has_widget_fields:
        raise spec_error("inject" if inject else "pages", "overlay_with_fields")
    return inject, pages


def _operand_kind(spec: FormSpec, operand: str, path: str) -> str:
    if "." in operand and operand.split(".", 1)[0] in spec.tables:
        table, col = operand.split(".", 1)
        column = spec.tables[table].row.get(col)
        if column is None:
            raise spec_error(path, "unknown_operand")
        return column.kind
    fld = spec.fields.get(operand)
    if fld is None:
        raise spec_error(path, "unknown_operand")
    return fld.kind


def _check_arithmetic_rule(spec: FormSpec, rule: Rule, path: str) -> None:
    operands = list(rule.of) if rule.op == "sum" else [rule.a or "", *rule.minus]
    kinds = {_operand_kind(spec, o, path) for o in [*operands, rule.equals or ""]}
    if len(kinds) != 1 or not kinds <= {"money", "integer"}:
        raise spec_error(path, "operand_kinds")


def _check_equals_rule(spec: FormSpec, rule: Rule, path: str) -> None:
    ka = _operand_kind(spec, rule.a or "", path).replace("-split", "")
    kb = _operand_kind(spec, rule.b or "", path).replace("-split", "")
    if ka != kb:
        raise spec_error(path, "operand_kinds")


def _check_count_rule(spec: FormSpec, rule: Rule, path: str) -> None:
    if (rule.of[0] if rule.of else "") not in spec.tables:
        raise spec_error(path, "unknown_operand")
    if _operand_kind(spec, rule.equals or "", path) != "integer":
        raise spec_error(path, "operand_kinds")


def _check_required_rule(spec: FormSpec, rule: Rule, path: str) -> None:
    _operand_kind(spec, rule.field or "", path)
    _check_is(spec.fields, rule.when, rule.is_value, path)


_RULE_CHECKS = {
    "sum": _check_arithmetic_rule,
    "difference": _check_arithmetic_rule,
    "equals": _check_equals_rule,
    "count": _check_count_rule,
    "required_if": _check_required_rule,
}


def _check_is(
    fields: dict[str, FieldSpec], when: str | None, is_value: str | None, path: str
) -> str:
    """Canonicalise `is` for the controlling field's kind; SpecError if it does not parse."""
    from .formats import FormatError, canonical

    ctrl = fields.get(when or "")
    if ctrl is None:
        raise spec_error(path, "unknown_operand")
    try:
        return canonical(ctrl, is_value or "")
    except FormatError:
        raise spec_error(path, "bad_is_value") from None


def _fix_field(fld: FieldSpec, peers: dict[str, FieldSpec], path: str) -> FieldSpec:
    if fld.required_if_when is None:
        return fld
    canon = _check_is(peers, fld.required_if_when, fld.required_if_is, path)
    return cast(FieldSpec, replace(fld, required_if_is=canon))


def _fix_table(table: TableSpec, path: str) -> TableSpec:
    row = {c: _fix_field(f, table.row, f"{path}.row.{c}.required_if") for c, f in table.row.items()}
    return cast(TableSpec, replace(table, row=row))


def _fix_rule(spec: FormSpec, rule: Rule, path: str) -> Rule:
    _RULE_CHECKS[rule.op](spec, rule, path)
    if rule.op != "required_if":
        return rule
    canon = _check_is(spec.fields, rule.when, rule.is_value, path)
    return cast(Rule, replace(rule, is_value=canon))


def _canonicalise_required_if(spec: FormSpec) -> FormSpec:
    """Check every rule and replace each `required_if` `is` with its canonical form."""
    new_fields = {
        n: _fix_field(f, spec.fields, f"fields.{n}.required_if") for n, f in spec.fields.items()
    }
    new_tables = {n: _fix_table(t, f"tables.{n}") for n, t in spec.tables.items()}
    rules = tuple(_fix_rule(spec, r, f"rules[{i}]") for i, r in enumerate(spec.rules))
    return cast(FormSpec, replace(spec, fields=new_fields, tables=new_tables, rules=rules))


# ------------------------------------------------------------------ public loaders


def parse_spec(text: str, source_path: str = "") -> FormSpec:
    """Parse and validate spec text; raises SpecError(code='E_SPEC')."""
    data = _load_yaml_mapping(text, "E_SPEC", "spec")
    _check_keys(data, _TOP_KEYS, "spec")
    for key in ("form", "template"):
        if key not in data:
            raise spec_error(f"spec.{key}", "missing_key")
    form = _as_str(data["form"], "form")
    if not re.fullmatch(FORM_ID_RE, form):
        raise spec_error("form", "bad_form_id")
    tmpl = _as_mapping(data["template"], "template")
    _check_keys(tmpl, ("path", "sha256"), "template")
    for key in ("path", "sha256"):
        if key not in tmpl:
            raise spec_error(f"template.{key}", "missing_key")
    sha = _as_str(tmpl["sha256"], "template.sha256")
    if not _SHA_RE.fullmatch(sha):
        raise spec_error("template.sha256", "bad_value")
    match = _enum(data, "match", "spec", ("full", "short"), "full")
    top_ctx = {"table": False, "f": False, "slots": 0}
    fields = {
        name: _build_field(name, _as_mapping(body, f"fields.{name}"), f"fields.{name}", top_ctx)
        for name, body in _as_mapping(data.get("fields"), "fields").items()
    }
    tables = {
        name: _build_table(name, body, f"tables.{name}")
        for name, body in _as_mapping(data.get("tables"), "tables").items()
    }
    for name in tables:
        if name in fields:
            raise spec_error(name, "duplicate_name")
    inject, pages = _build_overlay(data, bool(fields or tables))
    exact, prefixes = _ignore(data.get("ignore"), "ignore")
    rules = tuple(
        _build_rule(r, f"rules[{i}]") for i, r in enumerate(_as_list(data.get("rules"), "rules"))
    )
    spec = FormSpec(
        form=form,
        template_path=_as_str(tmpl["path"], "template.path"),
        template_sha256=sha.lower(),
        match=cast(MatchMode, match),
        fields=fields,
        tables=tables,
        ignore=exact,
        rules=rules,
        inject=inject,
        source_path=source_path,
        pages=pages,
        ignore_prefixes=prefixes,
        accept_warnings=_accept_warnings(data.get("accept_warnings"), "accept_warnings"),
    )
    return _canonicalise_required_if(spec)


def load_spec(path: str | os.PathLike[str]) -> FormSpec:
    """Read and parse a spec file; unreadable files raise SpecError(E_SPEC)."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise spec_error("spec", "unreadable") from None
    return parse_spec(text, str(p.resolve()))


def find_spec(form_id: str, *, explicit: str | None, fill_dir: str, fill_path: str) -> str:
    """Discovery order: --spec, $DANCING_BEAR_FORMS_DIR, ~/.config/dancing-bear/forms, fill dir."""
    if not re.fullmatch(FORM_ID_RE, form_id):
        raise spec_error("form", "bad_form_id", "E_FILL")
    candidates: list[str] = []
    if explicit:
        candidates.append(os.path.expanduser(explicit))
    else:
        env_dir = os.environ.get("DANCING_BEAR_FORMS_DIR")
        if env_dir:
            candidates.append(os.path.join(os.path.expanduser(env_dir), f"{form_id}.yaml"))
        candidates.append(os.path.expanduser(f"~/.config/dancing-bear/forms/{form_id}.yaml"))
        candidates.append(os.path.join(fill_dir, f"{form_id}.yaml"))
    for cand in candidates:
        if os.path.isfile(cand) and not _same_file(cand, fill_path):
            return cand
    raise SpecError("E_SPEC_NOT_FOUND", "", {"form": form_id})


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


# ------------------------------------------------------------------ dumping


def _field_dict(f: FieldSpec) -> dict[str, Any]:
    ref = FieldSpec(name=f.name, pdf="", kind=f.kind)
    out: dict[str, Any] = {}
    if f.pdf:
        out["pdf"] = f.pdf
    if f.slot_pdf is not None:
        out["slot_pdf"] = list(f.slot_pdf)
    out["kind"] = f.kind
    skip = {"name", "pdf", "kind", "required_if_when", "required_if_is", "options", "slot_pdf"}
    for dcf in dc_fields(FieldSpec):
        if dcf.name in skip:
            continue
        value = getattr(f, dcf.name)
        if value == getattr(ref, dcf.name):
            continue
        out[dcf.name] = list(value) if isinstance(value, tuple) else value
    if f.required_if_when is not None:
        out["required_if"] = {"when": f.required_if_when, "is": f.required_if_is}
    if f.options is not None:
        out["options"] = {
            k: {
                n: v for n, v in (("label", o.label), ("on", o.on), ("pdf", o.pdf)) if v is not None
            }
            for k, o in f.options.items()
        }
    return out


def _inject_dict(i: InjectSpec) -> dict[str, Any]:
    """Canonical mapping for one inject entry; optional keys equal to their defaults are omitted."""
    ref = _build_inject(i.name, {"kind": i.kind, "page": 1, **_REF_GEOMETRY[i.kind]}, "")
    out: dict[str, Any] = {"kind": i.kind, "page": i.page}
    for key in _INJECT_KEYS[i.kind]:
        if key in ("kind", "page", "rect", "options"):
            continue
        value = getattr(i, key)
        if key in _INJECT_REQUIRED[i.kind] or value != getattr(ref, key):
            out[key] = value
    if i.rect is not None:
        out["rect"] = list(i.rect)
    if i.options is not None:
        out["options"] = {n: {"rect": list(r)} for n, r in i.options.items()}
    return out


def _rule_dict(r: Rule) -> dict[str, Any]:
    if r.op == "sum":
        return {"sum": {"of": list(r.of) if len(r.of) != 1 else r.of[0], "equals": r.equals}}
    if r.op == "difference":
        return {"difference": {"a": r.a, "minus": list(r.minus), "equals": r.equals}}
    if r.op == "equals":
        return {"equals": {"a": r.a, "b": r.b}}
    if r.op == "count":
        return {"count": {"of": r.of[0], "equals": r.equals}}
    return {"required_if": {"field": r.field, "when": r.when, "is": r.is_value}}


def _accept_warnings(raw: Any, path: str) -> frozenset[str]:
    if raw is None:
        return frozenset()
    codes = _str_list(raw, path)
    for i, code in enumerate(codes):
        if code not in ACCEPTABLE_WARNINGS:
            raise spec_error(f"{path}[{i}]", "bad_value")
    return frozenset(codes)


def dump_spec(spec: FormSpec) -> str:
    """Canonical YAML text (round-trips through parse_spec)."""
    from core.yamlio import dump_yaml_text

    data: dict[str, Any] = {
        "form": spec.form,
        "template": {"path": spec.template_path, "sha256": spec.template_sha256},
        "match": spec.match,
        "fields": {n: _field_dict(f) for n, f in spec.fields.items()},
    }
    if spec.tables:
        data["tables"] = {
            n: {
                **{
                    k: v
                    for k, v in (
                        ("slots", t.slots),
                        ("min_rows", t.min_rows or None),
                        ("stride", t.stride),
                        ("n_omit_first", t.n_omit_first or None),
                    )
                    if v is not None
                },
                "unused_slots": t.unused_slots,
                "row": {c: _field_dict(f) for c, f in t.row.items()},
            }
            for n, t in spec.tables.items()
        }
    ignore: list[Any] = [*spec.ignore, *({"prefix": p} for p in spec.ignore_prefixes)]
    if ignore:
        data["ignore"] = ignore
    if spec.accept_warnings:
        data["accept_warnings"] = sorted(spec.accept_warnings)
    if spec.rules:
        data["rules"] = [_rule_dict(r) for r in spec.rules]
    if spec.pages:
        data["pages"] = list(spec.pages)
    if spec.inject or spec.pages:
        data["inject"] = {n: _inject_dict(i) for n, i in spec.inject.items()}
    return dump_yaml_text(data)
