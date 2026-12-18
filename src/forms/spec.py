"""Form spec: strict loader, dataclasses and discovery.

A spec maps logical field names to widgets in one blank AcroForm template. It
holds no fill values; errors carry a code, a path and enum-word reasons only.
"""

from __future__ import annotations

import difflib
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from dataclasses import fields as dc_fields
from pathlib import Path
from typing import Any, Literal, cast

from .report import Param, render_message

FieldKind = Literal[
    "text", "money", "integer", "date", "date-split", "split", "comb", "choice", "checkbox"
]
MatchMode = Literal["full", "short"]
DATE_PARTS: tuple[str, ...] = ("year", "month", "day")
MONEY_SPLIT_PARTS: tuple[str, ...] = ("dollars", "cents")
FORM_ID_RE: str = r"[a-z0-9_-]+"
# Shape of a logical field/table/column name. A fill key outside it is not echoed
# in reports: a mis-indented fill can put a value in key position.
LOGICAL_NAME_RE: str = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
INVALID_KEY: str = "(invalid-key)"

KINDS: tuple[str, ...] = (
    "text",
    "money",
    "integer",
    "date",
    "date-split",
    "split",
    "comb",
    "choice",
    "checkbox",
)
_ORDER_PARTS = {
    "ymd": ("year", "month", "day"),
    "dmy": ("day", "month", "year"),
    "mdy": ("month", "day", "year"),
}
_TOP_KEYS = ("form", "template", "match", "fields", "tables", "ignore", "rules", "inject")
_TABLE_KEYS = ("slots", "min_rows", "stride", "n_omit_first", "unused_slots", "row")
_RULE_OPS = ("sum", "difference", "equals", "count", "required_if")
_RULE_KEYS = {
    "sum": ("of", "equals"),
    "difference": ("a", "minus", "equals"),
    "equals": ("a", "b"),
    "count": ("of", "equals"),
    "required_if": ("field", "when", "is"),
}
_INJECT_KEYS = ("page", "x", "y", "font", "align")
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
# YAML keys whose scalar values are always strings (never typed by YAML 1.1)
_STR_VALUE_KEYS = frozenset(
    {"form", "path", "sha256", "match", "pdf", "kind", "on", "label", "thousands", "symbol",
     "sep", "is", "prefix", "order", "charset", "align", "negative", "split", "unused_slots",
     "when", "field", "equals", "a", "b", "of", "minus", "ignore", "slot_pdf", "parts"}
)  # fmt: skip
_STR_MAPPING_KEYS = frozenset({"part_pdf"})
_SHA_RE = re.compile(r"[0-9a-fA-F]{64}")
_STR_TAG = "tag:yaml.org,2002:str"
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")
_WIDTH_FORM_RE = re.compile(r"([nif]):0([1-9])")


class SpecError(ValueError):
    """Invalid spec/fill structure. Carries code + path + params, never a value."""

    def __init__(
        self, code: str = "E_SPEC", path: str = "", params: dict[str, Param] | None = None
    ) -> None:
        self.code = code
        self.path = path
        self.params: dict[str, Param] = dict(params or {})
        super().__init__(render_message(code, self.message_params))

    @property
    def message_params(self) -> dict[str, Param]:
        """Template parameters; a YAML syntax error (line/column only) renders reason yaml_syntax."""
        if "line" in self.params:
            return {"reason": "yaml_syntax", **self.params}
        return dict(self.params)


def spec_error(path: str, reason: str, code: str = "E_SPEC") -> SpecError:
    """SpecError with an enum-word ``reason``."""
    return SpecError(code, path, {"reason": reason})


def yaml_syntax_error(code: str, exc: BaseException) -> SpecError:
    """SpecError carrying only line/column (1-based) from a YAML error mark; never the problem text."""
    mark = getattr(exc, "problem_mark", None)
    if mark is None:
        return SpecError(code, "", {"reason": "yaml_syntax"})
    line, column = mark.line + 1, mark.column + 1
    return SpecError(code, f"line {line}, column {column}", {"line": line, "column": column})


def is_logical_name(key: str) -> bool:
    """True when ``key`` is shaped like a logical name (safe to name in a report)."""
    return re.fullmatch(LOGICAL_NAME_RE, key) is not None


def safe_key(key: str) -> str:
    """``key`` when it looks like a logical name, else a fixed placeholder (never the text)."""
    return key if is_logical_name(key) else INVALID_KEY


def did_you_mean(name: str, candidates: list[str] | tuple[str, ...]) -> str:
    """Closest candidate name, or 'none'."""
    match = difflib.get_close_matches(name, list(candidates), n=1)
    return match[0] if match else "none"


# ------------------------------------------------------------------ dataclasses


@dataclass(frozen=True)
class OptionSpec:
    """One choice option: printed label + on-state + optional own widget."""

    label: str | None
    on: str | None
    pdf: str | None = None


@dataclass(frozen=True)
class FieldSpec:
    """One mapped field (top-level field or table column)."""

    name: str
    pdf: str
    kind: FieldKind
    font: int = 9
    required: bool = False
    required_if_when: str | None = None
    required_if_is: str | None = None
    max_len: int | None = None
    decimals: int = 2
    thousands: str = ""
    symbol: str = ""
    max_digits: int = 7
    allow_negative: bool = False
    order: str = "ymd"
    sep: str = "-"
    year: int = 4
    parts: tuple[str, ...] = DATE_PARTS
    part_pdf: dict[str, str] | None = None
    length: int | None = None
    align: str = "left"
    options: dict[str, OptionSpec] | None = None
    label: str | None = None
    on: str | None = None
    base: int | None = None
    negative: str = "minus"
    split: str | None = None
    widths: tuple[int, ...] | None = None
    charset: str = "digits"
    slot_pdf: tuple[str, ...] | None = None


@dataclass(frozen=True)
class TableSpec:
    """A repeating block of rows."""

    name: str
    slots: int
    min_rows: int = 0
    stride: int | None = None
    n_omit_first: bool = False
    unused_slots: str = "clear"
    row: dict[str, FieldSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class InjectSpec:
    """Phase-2 coordinate injection target."""

    name: str
    page: int
    x: float
    y: float
    font: int = 9
    align: str = "left"


@dataclass(frozen=True)
class Rule:
    """One fixed-vocabulary rule. Exactly the keys for its ``op`` are set."""

    op: Literal["sum", "difference", "equals", "count", "required_if"]
    of: tuple[str, ...] = ()
    minus: tuple[str, ...] = ()
    equals: str | None = None
    a: str | None = None
    b: str | None = None
    field: str | None = None
    when: str | None = None
    is_value: str | None = None


@dataclass(frozen=True)
class FormSpec:
    """A parsed, validated form spec."""

    form: str
    template_path: str
    template_sha256: str
    match: MatchMode
    fields: dict[str, FieldSpec]
    tables: dict[str, TableSpec]
    ignore: tuple[str, ...]
    rules: tuple[Rule, ...]
    inject: dict[str, InjectSpec]
    source_path: str
    ignore_prefixes: tuple[str, ...] = ()

    def template_abspath(self) -> str:
        """template_path resolved against the spec file's directory."""
        if os.path.isabs(self.template_path):
            return self.template_path
        base = os.path.dirname(self.source_path) if self.source_path else ""
        return os.path.abspath(os.path.join(base, self.template_path))


# ------------------------------------------------------------------ YAML loading


def _force_str(node: Any) -> None:
    """Pin scalar nodes (and scalars in sequences) to the str tag."""
    from yaml.nodes import ScalarNode, SequenceNode

    if isinstance(node, ScalarNode):
        node.tag = _STR_TAG
    elif isinstance(node, SequenceNode):
        for child in node.value:
            _force_str(child)


def _force_entry(key_node: Any, value_node: Any) -> None:
    """Keys are always text; identifier-valued keys keep their values as text."""
    from yaml.nodes import MappingNode, ScalarNode

    if not isinstance(key_node, ScalarNode):
        return
    key_node.tag = _STR_TAG
    if key_node.value in _STR_VALUE_KEYS:
        _force_str(value_node)
    elif key_node.value in _STR_MAPPING_KEYS and isinstance(value_node, MappingNode):
        for _, child in value_node.value:
            _force_str(child)


def _spec_loader_class() -> Any:
    """SafeLoader that keeps identifier-like scalars (sha256, pdf, on, ...) as text."""
    import yaml

    class SpecLoader(yaml.SafeLoader):
        def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
            if isinstance(node, yaml.MappingNode):
                for key_node, value_node in node.value:
                    _force_entry(key_node, value_node)
            return super().construct_mapping(node, deep)

    return SpecLoader


def _load_yaml_mapping(text: str, code: str, what: str) -> dict[str, Any]:
    import yaml

    try:
        data = yaml.load(text, Loader=_spec_loader_class())  # nosec B506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise yaml_syntax_error(code, exc) from None
    if not isinstance(data, dict):
        raise spec_error(what, "not_a_mapping", code)
    return data


# ------------------------------------------------------------------ typed readers


def _as_str(v: Any, path: str) -> str:
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        raise spec_error(path, "bad_type")
    return str(v)


def _as_int(v: Any, path: str, *, minimum: int | None = None) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise spec_error(path, "bad_type")
    if minimum is not None and v < minimum:
        raise spec_error(path, "bad_value")
    return v


def _as_bool(v: Any, path: str) -> bool:
    if not isinstance(v, bool):
        raise spec_error(path, "bad_type")
    return v


def _as_mapping(v: Any, path: str) -> dict[str, Any]:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise spec_error(path, "not_a_mapping")
    return v


def _as_list(v: Any, path: str) -> list[Any]:
    if v is None:
        return []
    if not isinstance(v, list):
        raise spec_error(path, "not_a_list")
    return v


def _str_list(v: Any, path: str) -> tuple[str, ...]:
    return tuple(_as_str(x, f"{path}[{i}]") for i, x in enumerate(_as_list(v, path)))


def _check_keys(d: dict[str, Any], allowed: tuple[str, ...], path: str) -> None:
    for key in d:
        if key not in allowed:
            hint = did_you_mean(key, allowed)
            raise spec_error(f"{path}.{key}", f"unknown_key, closest {hint}")


# ------------------------------------------------------------------ placeholders


def _placeholder_ok(name: str, *, part: bool, table: bool, f: bool) -> bool:
    if name == "part":
        return part
    if name in ("n", "i"):
        return table
    if name == "f":
        return table and f
    width_form = _WIDTH_FORM_RE.fullmatch(name)
    if width_form is None:
        return False
    return table and (f or width_form.group(1) != "f")


def check_pattern(pattern: str, path: str, *, part: bool, table: bool, f: bool) -> None:
    """Validate placeholders in a pdf name pattern for its context."""
    stripped = _PLACEHOLDER_RE.sub("", pattern)
    if "{" in stripped or "}" in stripped:
        raise spec_error(path, "bad_placeholder")
    found = _PLACEHOLDER_RE.findall(pattern)
    if not all(_placeholder_ok(ph, part=part, table=table, f=f) for ph in found):
        raise spec_error(path, "bad_placeholder")


def _has_token(pattern: str, name: str) -> bool:
    return any(t == name or t.startswith(f"{name}:") for t in _PLACEHOLDER_RE.findall(pattern))


# ------------------------------------------------------------------ field building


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


def _build_inject(name: str, raw: Any, path: str) -> InjectSpec:
    d = _as_mapping(raw, path)
    _check_keys(d, _INJECT_KEYS, path)
    for key in ("page", "x", "y"):
        if key not in d:
            raise spec_error(f"{path}.{key}", "missing_key")
    coords = []
    for key in ("x", "y"):
        v = d[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise spec_error(f"{path}.{key}", "bad_type")
        coords.append(float(v))
    return InjectSpec(
        name=name,
        page=_as_int(d["page"], f"{path}.page", minimum=1),
        x=coords[0],
        y=coords[1],
        font=_get(d, "font", path, _as_int, 9, minimum=1),
        align=_enum(d, "align", path, ("left", "center", "right"), "left"),
    )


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
    inject = {
        name: _build_inject(name, body, f"inject.{name}")
        for name, body in _as_mapping(data.get("inject"), "inject").items()
    }
    for name in [*tables, *inject]:
        if sum(name in group for group in (fields, tables, inject)) > 1:
            raise spec_error(name, "duplicate_name")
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
        ignore_prefixes=prefixes,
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
    if spec.rules:
        data["rules"] = [_rule_dict(r) for r in spec.rules]
    if spec.inject:
        data["inject"] = {
            n: {"page": i.page, "x": i.x, "y": i.y, "font": i.font, "align": i.align}
            for n, i in spec.inject.items()
        }
    return dump_yaml_text(data)
