"""Builders turning raw spec mappings into field, table, rule and inject specs."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, cast

from .spec_model import (
    DATE_PARTS,
    KINDS,
    MONEY_SPLIT_PARTS,
    FieldKind,
    FieldSpec,
    InjectSpec,
    OptionSpec,
    Rect,
    Rule,
    TableSpec,
    did_you_mean,
    spec_error,
)
from .spec_readers import (
    _PLACEHOLDER_RE,
    _as_bool,
    _as_int,
    _as_list,
    _as_mapping,
    _as_str,
    _check_keys,
    _has_token,
    _str_list,
    check_pattern,
)

_ORDER_PARTS = {
    "ymd": ("year", "month", "day"),
    "dmy": ("day", "month", "year"),
    "mdy": ("month", "day", "year"),
}
_TABLE_KEYS = ("slots", "min_rows", "stride", "n_omit_first", "unused_slots", "row")
_RULE_OPS = ("sum", "difference", "equals", "count", "required_if")
_RULE_KEYS = {
    "sum": ("of", "equals"),
    "difference": ("a", "minus", "equals"),
    "equals": ("a", "b"),
    "count": ("of", "equals"),
    "required_if": ("field", "when", "is"),
}
_INJECT_COMMON = ("kind", "page", "required")
_INJECT_KEYS: dict[str, tuple[str, ...]] = {
    "text": (*_INJECT_COMMON, "rect", "font", "min_font", "pad", "align"),
    "comb": (*_INJECT_COMMON, "x", "y0", "y1", "cells", "cell_width", "font", "charset", "align"),
    "checkbox": (*_INJECT_COMMON, "rect"),
    "choice": (*_INJECT_COMMON, "options"),
}
_INJECT_REQUIRED: dict[str, tuple[str, ...]] = {
    "text": ("rect",),
    "comb": ("x", "y0", "y1", "cells", "cell_width"),
    "checkbox": ("rect",),
    "choice": ("options",),
}
_INJECT_ALIGNS: dict[str, tuple[str, ...]] = {
    "text": ("left", "center", "right"),
    "comb": ("left", "right"),
}
_INJECT_CHARSETS = ("any", "digits", "alnum")
# Generous cap on comb cells per entry (real forms use well under 100); rejects
# absurd counts at parse time, before preflight/validation allocate per cell.
_INJECT_MAX_COMB_CELLS = 256
_INJECT_DEFAULT_FONT = {"text": 10.0, "comb": 11.0}
# option -> kinds that accept it
_KIND_OPTIONS: dict[str, tuple[str, ...]] = {
    "max_len": ("text",),
    "decimals": ("money",),
    "thousands": ("money",),
    "symbol": ("money",),
    "allow_negative": ("money",),
    "negative": ("money",),
    "split": ("money",),
    "max_digits": ("money", "integer"),
    "order": ("date", "date-split"),
    "sep": ("date",),
    "year": ("date", "date-split"),
    "parts": ("date-split",),
    "part_pdf": ("date-split", "split", "money"),
    "widths": ("split",),
    "charset": ("split",),
    "length": ("comb",),
    "align": ("comb",),
    "options": ("choice",),
    "label": ("checkbox", "choice"),
    "on": ("checkbox", "choice"),
}
_FIELD_KEYS = (
    "pdf",
    "slot_pdf",
    "kind",
    "font",
    "required",
    "required_if",
    "base",
    *_KIND_OPTIONS,
)
_OPTION_KEYS = ("label", "on", "pdf")


def _get(
    d: dict[str, Any],
    key: str,
    path: str,
    reader: Callable[..., Any],
    default: Any = None,
    **kw: Any,
) -> Any:
    """Read ``d[key]`` through ``reader`` or return ``default`` when absent."""
    return reader(d[key], f"{path}.{key}", **kw) if key in d else default


def _options(raw: Any, path: str) -> dict[str, OptionSpec]:
    out: dict[str, OptionSpec] = {}
    for key, body in _as_mapping(raw, path).items():
        opath = f"{path}.{key}"
        d = _as_mapping(body, opath)
        _check_keys(d, _OPTION_KEYS, opath)
        out[str(key)] = OptionSpec(
            label=_get(d, "label", opath, _as_str),
            on=_get(d, "on", opath, _as_str),
            pdf=_get(d, "pdf", opath, _as_str),
        )
    if not out:
        raise spec_error(path, "empty")
    return out


def _choice_options(d: dict[str, Any], path: str) -> dict[str, OptionSpec]:
    if "options" in d:
        if "on" in d:
            raise spec_error(f"{path}.on", "conflicts_with_options")
        return _options(d["options"], f"{path}.options")
    if "on" in d:
        return {"true": OptionSpec(_get(d, "label", path, _as_str), _as_str(d["on"], f"{path}.on"))}
    raise spec_error(f"{path}.options", "missing_key")


def _build_choice(d: dict[str, Any], path: str, pdf: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """Resolve options/on shorthand/pdf for a choice field."""
    options = _choice_options(d, path)
    own = [o.pdf is not None for o in options.values()]
    if any(own) and not all(own):
        raise spec_error(f"{path}.options", "option_pdf_partial")
    if all(own) and pdf:
        raise spec_error(f"{path}.pdf", "choice_pdf_twice")
    if not all(own) and not pdf:
        raise spec_error(f"{path}.pdf", "missing_key")
    for key, opt in options.items():
        if opt.pdf is not None:
            where = f"{path}.options.{key}.pdf"
            check_pattern(opt.pdf, where, part=False, table=ctx["table"], f=ctx["f"])
    return {"options": options}


def _check_money_split(d: dict[str, Any], path: str, decimals: int) -> str:
    value = _as_str(d["split"], f"{path}.split")
    if value != "dollars_cents":
        raise spec_error(f"{path}.split", "bad_value")
    if decimals != 2:
        raise spec_error(f"{path}.split", "split_needs_decimals_2")
    if d.get("negative") == "paren":
        raise spec_error(f"{path}.negative", "paren_with_split")
    return value


def _enum(d: dict[str, Any], key: str, path: str, allowed: tuple[str, ...], default: str) -> str:
    if key not in d:
        return default
    value = _as_str(d[key], f"{path}.{key}")
    if value not in allowed:
        raise spec_error(f"{path}.{key}", "bad_value")
    return value


_INT_MINIMUM = {"max_len": 1, "decimals": 0, "max_digits": 1, "length": 1}
_ENUM_OPTIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "negative": (("minus", "paren"), "minus"),
    "order": (tuple(_ORDER_PARTS), "ymd"),
    "sep": (("-", "/", "."), "-"),
    "align": (("left", "right"), "left"),
    "charset": (("digits", "alnum"), "digits"),
}


def _simple_options(d: dict[str, Any], kind: str, path: str) -> dict[str, Any]:
    """Scalar kind-specific options, converted and range-checked."""
    out: dict[str, Any] = {
        key: _as_int(d[key], f"{path}.{key}", minimum=low)
        for key, low in _INT_MINIMUM.items()
        if key in d
    }
    for key in ("thousands", "symbol"):
        if key in d:
            out[key] = _as_str(d[key], f"{path}.{key}")
    if "allow_negative" in d:
        out["allow_negative"] = _as_bool(d["allow_negative"], f"{path}.allow_negative")
    if "year" in d:
        out["year"] = _as_int(d["year"], f"{path}.year")
        if out["year"] not in (2, 4):
            raise spec_error(f"{path}.year", "bad_value")
    for key, (allowed, default) in _ENUM_OPTIONS.items():
        out[key] = _enum(d, key, path, allowed, default)
    if kind == "checkbox":
        for key in ("label", "on"):
            if key in d:
                out[key] = _as_str(d[key], f"{path}.{key}")
    return out


def _date_split_parts(d: dict[str, Any], path: str, order: str) -> tuple[str, ...]:
    names = _get(d, "parts", path, _str_list, _ORDER_PARTS[order])
    if sorted(names) != sorted(DATE_PARTS):
        raise spec_error(f"{path}.parts", "bad_value")
    return names


def _split_widths(d: dict[str, Any], path: str) -> tuple[int, ...]:
    if "widths" not in d:
        raise spec_error(f"{path}.widths", "missing_key")
    raw = _as_list(d["widths"], f"{path}.widths")
    widths = tuple(_as_int(w, f"{path}.widths[{i}]", minimum=1) for i, w in enumerate(raw))
    if not widths:
        raise spec_error(f"{path}.widths", "empty")
    return widths


def _build_parts(d: dict[str, Any], kind: str, path: str, opts: dict[str, Any]) -> dict[str, Any]:
    """Multi-part kinds: date-split, split, split money."""
    out: dict[str, Any] = {}
    names: tuple[str, ...] = ()
    if kind == "date-split":
        names = out["parts"] = _date_split_parts(d, path, opts.get("order", "ymd"))
    elif kind == "split":
        out["widths"] = _split_widths(d, path)
        names = tuple(str(i + 1) for i in range(len(out["widths"])))
    elif kind == "money" and "split" in d:
        names = MONEY_SPLIT_PARTS
    if "part_pdf" in d:
        if not names:
            raise spec_error(f"{path}.part_pdf", "option_not_for_kind")
        part_pdf = {
            k: _as_str(v, f"{path}.part_pdf.{k}")
            for k, v in _as_mapping(d["part_pdf"], f"{path}.part_pdf").items()
        }
        if sorted(part_pdf) != sorted(names):
            raise spec_error(f"{path}.part_pdf", "bad_value")
        out["part_pdf"] = part_pdf
    return out


def _check_placement(d: dict[str, Any], kind: str, path: str, ctx: dict[str, Any]) -> None:
    """Options valid for the kind and the context (table vs top level)."""
    for key in d:
        allowed = _KIND_OPTIONS.get(key)
        if allowed is not None and kind not in allowed:
            raise spec_error(f"{path}.{key}", "option_not_for_kind")
    for key, reason in (("slot_pdf", "slot_pdf_outside_table"), ("base", "base_outside_table")):
        if key in d and not ctx["table"]:
            raise spec_error(f"{path}.{key}", reason)
    if kind == "comb" and "length" not in d:
        raise spec_error(f"{path}.length", "missing_key")


def _slot_pdf(d: dict[str, Any], path: str, ctx: dict[str, Any]) -> tuple[str, ...] | None:
    if "slot_pdf" not in d:
        return None
    names = _str_list(d["slot_pdf"], f"{path}.slot_pdf")
    if len(names) != ctx["slots"]:
        raise spec_error(f"{path}.slot_pdf", "bad_length")
    return names


def _kind_extras(
    d: dict[str, Any], kind: str, path: str, pdf: str, opts: dict[str, Any], ctx: dict[str, Any]
) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if kind == "choice":
        extra = _build_choice(d, path, pdf, ctx)
    if kind == "money" and "split" in d:
        extra["split"] = _check_money_split(d, path, opts.get("decimals", 2))
    extra.update(_build_parts(d, kind, path, {**opts, **extra}))
    return extra


def _read_kind(d: dict[str, Any], path: str) -> str:
    if "kind" not in d:
        raise spec_error(f"{path}.kind", "missing_key")
    kind = _as_str(d["kind"], f"{path}.kind")
    if kind not in KINDS:
        raise spec_error(f"{path}.kind", "bad_kind")
    return kind


def _build_field(name: str, d: dict[str, Any], path: str, ctx: dict[str, Any]) -> FieldSpec:
    """One FieldSpec from a FieldDef mapping. ``ctx``: table/f flags and slots."""
    _check_keys(d, _FIELD_KEYS, path)
    kind = _read_kind(d, path)
    _check_placement(d, kind, path, ctx)
    pdf = _get(d, "pdf", path, _as_str, "")
    opts = _simple_options(d, kind, path)
    extra = _kind_extras(d, kind, path, pdf, opts, ctx)
    multipart = kind in ("date-split", "split") or bool(extra.get("split"))
    _check_naming(d, path, pdf, extra, multipart=multipart, ctx=ctx)
    when, is_raw = _required_if(d, path)
    return FieldSpec(
        name=name,
        pdf=pdf,
        kind=cast(FieldKind, kind),
        font=_get(d, "font", path, _as_int, 9, minimum=1),
        required=_get(d, "required", path, _as_bool, False),
        required_if_when=when,
        required_if_is=is_raw,
        base=_get(d, "base", path, _as_int),
        slot_pdf=_slot_pdf(d, path, ctx),
        **opts,
        **extra,
    )


def _required_if(d: dict[str, Any], path: str) -> tuple[str | None, str | None]:
    if "required_if" not in d:
        return None, None
    body = _as_mapping(d["required_if"], f"{path}.required_if")
    _check_keys(body, ("when", "is"), f"{path}.required_if")
    for key in ("when", "is"):
        if key not in body:
            raise spec_error(f"{path}.required_if.{key}", "missing_key")
    return (
        _as_str(body["when"], f"{path}.required_if.when"),
        _as_str(body["is"], f"{path}.required_if.is"),
    )


def _check_pdf_pattern(
    d: dict[str, Any],
    path: str,
    pdf: str,
    extra: dict[str, Any],
    multipart: bool,
    ctx: dict[str, Any],
) -> None:
    check_pattern(pdf, f"{path}.pdf", part=multipart, table=ctx["table"], f=ctx["f"])
    if _has_token(pdf, "f") and ("base" not in d or not ctx["f"]):
        raise spec_error(f"{path}.pdf", "bad_placeholder")
    if multipart and "part_pdf" not in extra and not _has_token(pdf, "part"):
        raise spec_error(f"{path}.pdf", "needs_part")


def _check_naming(
    d: dict[str, Any],
    path: str,
    pdf: str,
    extra: dict[str, Any],
    *,
    multipart: bool,
    ctx: dict[str, Any],
) -> None:
    """Exactly one way of naming the widget(s); placeholders valid for the context."""
    options = extra.get("options") or {}
    option_pdfs = bool(options) and all(o.pdf is not None for o in options.values())
    if "slot_pdf" in d:
        if pdf:
            raise spec_error(f"{path}.slot_pdf", "slot_pdf_with_pdf")
        return
    if not (pdf or option_pdfs or "part_pdf" in extra):
        raise spec_error(f"{path}.pdf", "missing_key")
    if pdf:
        _check_pdf_pattern(d, path, pdf, extra, multipart, ctx)
    for key, value in (extra.get("part_pdf") or {}).items():
        check_pattern(value, f"{path}.part_pdf.{key}", part=False, table=ctx["table"], f=ctx["f"])


# ------------------------------------------------------------------ tables, rules


def _build_table(name: str, raw: Any, path: str) -> TableSpec:
    d = _as_mapping(raw, path)
    _check_keys(d, _TABLE_KEYS, path)
    if "slots" not in d:
        raise spec_error(f"{path}.slots", "missing_key")
    slots = _as_int(d["slots"], f"{path}.slots", minimum=1)
    stride = _get(d, "stride", path, _as_int, None, minimum=1)
    ctx = {"table": True, "f": stride is not None, "slots": slots}
    row = {
        col: _build_field(col, _as_mapping(body, f"{path}.row.{col}"), f"{path}.row.{col}", ctx)
        for col, body in _as_mapping(d.get("row"), f"{path}.row").items()
    }
    if not row:
        raise spec_error(f"{path}.row", "empty")
    return TableSpec(
        name=name,
        slots=slots,
        min_rows=_get(d, "min_rows", path, _as_int, 0, minimum=0),
        stride=stride,
        n_omit_first=_get(d, "n_omit_first", path, _as_bool, False),
        unused_slots=_enum(d, "unused_slots", path, ("clear",), "clear"),
        row=row,
    )


def _rule_operands(d: dict[str, Any], path: str) -> tuple[str, ...]:
    """`of:` as a tuple; a scalar loads as a 1-tuple."""
    if "of" not in d:
        return ()
    if isinstance(d["of"], list):
        return _str_list(d["of"], f"{path}.of")
    return (_as_str(d["of"], f"{path}.of"),)


def _build_rule(raw: Any, path: str) -> Rule:
    body = _as_mapping(raw, path)
    if len(body) != 1:
        raise spec_error(path, "bad_rule")
    op, args = next(iter(body.items()))
    if op not in _RULE_OPS:
        hint = did_you_mean(op, _RULE_OPS)
        raise spec_error(f"{path}.{op}", f"unknown_rule, closest {hint}")
    rpath = f"{path}.{op}"
    d = _as_mapping(args, rpath)
    _check_keys(d, _RULE_KEYS[op], rpath)
    for key in _RULE_KEYS[op]:
        if key not in d:
            raise spec_error(f"{rpath}.{key}", "missing_key")
    return Rule(
        op=cast(Any, op),
        of=_rule_operands(d, rpath),
        minus=_get(d, "minus", rpath, _str_list, ()),
        equals=_get(d, "equals", rpath, _as_str),
        a=_get(d, "a", rpath, _as_str),
        b=_get(d, "b", rpath, _as_str),
        field=_get(d, "field", rpath, _as_str),
        when=_get(d, "when", rpath, _as_str),
        is_value=_get(d, "is", rpath, _as_str),
    )


def _as_number(v: Any, path: str, *, minimum: float | None = None) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise spec_error(path, "bad_type")
    if not math.isfinite(v):
        raise spec_error(path, "bad_value")
    if minimum is not None and v < minimum:
        raise spec_error(path, "bad_value")
    return float(v)


def _as_rect(v: Any, path: str) -> Rect:
    """[x0, y0, x1, y1] with x0 < x1 and y0 < y1."""
    nums = [_as_number(x, f"{path}[{i}]") for i, x in enumerate(_as_list(v, path))]
    if len(nums) != 4:
        raise spec_error(path, "bad_value")
    x0, y0, x1, y1 = nums
    if x0 >= x1 or y0 >= y1:
        raise spec_error(path, "bad_value")
    return (x0, y0, x1, y1)


def _inject_options(raw: Any, path: str) -> dict[str, Rect]:
    out: dict[str, Rect] = {}
    for key, body in _as_mapping(raw, path).items():
        opath = f"{path}.{key}"
        d = _as_mapping(body, opath)
        _check_keys(d, ("rect",), opath)
        if "rect" not in d:
            raise spec_error(f"{opath}.rect", "missing_key")
        out[str(key)] = _as_rect(d["rect"], f"{opath}.rect")
    if not out:
        raise spec_error(path, "bad_value")
    return out


def _build_inject(name: str, raw: Any, path: str) -> InjectSpec:
    d = _as_mapping(raw, path)
    if "kind" not in d:
        raise spec_error(f"{path}.kind", "missing_key")
    kind = _enum(d, "kind", path, tuple(_INJECT_KEYS), "text")
    _check_keys(d, _INJECT_KEYS[kind], path)
    for key in ("page", *_INJECT_REQUIRED[kind]):
        if key not in d:
            raise spec_error(f"{path}.{key}", "missing_key")
    font = _get(d, "font", path, _as_number, _INJECT_DEFAULT_FONT.get(kind, 10.0), minimum=1)
    min_font = _get(d, "min_font", path, _as_number, 5.0, minimum=1)
    if kind == "text" and min_font > font:
        raise spec_error(f"{path}.min_font", "bad_value")
    entry = InjectSpec(
        name=name,
        kind=cast(Any, kind),
        page=_as_int(d["page"], f"{path}.page", minimum=1),
        rect=_get(d, "rect", path, _as_rect),
        options=_get(d, "options", path, _inject_options),
        x=_get(d, "x", path, _as_number, 0.0),
        y0=_get(d, "y0", path, _as_number, 0.0),
        y1=_get(d, "y1", path, _as_number, 0.0),
        cells=_get(d, "cells", path, _as_int, 0, minimum=1),
        cell_width=_get(d, "cell_width", path, _as_number, 0.0, minimum=0.1),
        font=font,
        min_font=min_font,
        pad=_get(d, "pad", path, _as_number, 3.0, minimum=0),
        align=_enum(d, "align", path, _INJECT_ALIGNS.get(kind, ("left",)), "left"),
        charset=_enum(d, "charset", path, _INJECT_CHARSETS, "any"),
        required=_get(d, "required", path, _as_bool, False),
    )
    if kind == "comb" and entry.y0 >= entry.y1:
        raise spec_error(f"{path}.y1", "bad_value")
    if entry.cells > _INJECT_MAX_COMB_CELLS:
        raise spec_error(f"{path}.cells", "bad_value")
    return entry


def _ignore(raw: Any, path: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    exact: list[str] = []
    prefixes: list[str] = []
    for i, item in enumerate(_as_list(raw, path)):
        ipath = f"{path}[{i}]"
        if isinstance(item, dict):
            prefixes.append(_ignore_prefix(item, ipath))
        elif isinstance(item, str):
            exact.append(item)
        else:
            raise spec_error(ipath, "bad_type")
    return tuple(exact), tuple(prefixes)


def _ignore_prefix(item: dict[str, Any], path: str) -> str:
    _check_keys(item, ("prefix",), path)
    if "prefix" not in item:
        raise spec_error(f"{path}.prefix", "missing_key")
    prefix = _as_str(item["prefix"], f"{path}.prefix")
    if not prefix or _PLACEHOLDER_RE.search(prefix) or "*" in prefix:
        raise spec_error(f"{path}.prefix", "bad_value")
    return prefix


# ------------------------------------------------------------------ cross-checks
