"""Form spec model: kinds, errors and frozen spec dataclasses."""

from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass, field
from typing import Literal

from .report import Param, render_message

FieldKind = Literal[
    "text", "money", "integer", "date", "date-split", "split", "comb", "choice", "checkbox"
]
MatchMode = Literal["full", "short"]
InjectKind = Literal["text", "comb", "checkbox", "choice"]
Rect = tuple[float, float, float, float]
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
    """One coordinate-injection target on a widget-less template (PDF points, top-left origin).

    ``text`` and ``checkbox`` use ``rect``; ``comb`` uses ``x``/``y0``/``y1``/``cells``/
    ``cell_width``; ``choice`` uses ``options`` (option name -> rect).
    """

    name: str
    kind: InjectKind
    page: int
    rect: Rect | None = None
    options: dict[str, Rect] | None = None
    x: float = 0.0
    y0: float = 0.0
    y1: float = 0.0
    cells: int = 0
    cell_width: float = 0.0
    font: float = 10.0
    min_font: float = 5.0
    pad: float = 3.0
    align: str = "left"
    charset: str = "any"
    required: bool = False

    def rects(self) -> dict[str, Rect]:
        """Every target rectangle by sub-name ("" for the entry itself, option names for a choice)."""
        if self.kind == "choice":
            return dict(self.options or {})
        if self.kind == "comb":
            return {
                str(i): (
                    self.x + i * self.cell_width,
                    self.y0,
                    self.x + (i + 1) * self.cell_width,
                    self.y1,
                )
                for i in range(self.cells)
            }
        return {"": self.rect or (0.0, 0.0, 0.0, 0.0)}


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
    accept_warnings: frozenset[str] = frozenset()
    pages: tuple[int, ...] = ()

    @property
    def is_overlay(self) -> bool:
        """True for an inject-only spec (coordinate overlay, no widget mapping)."""
        return bool(self.inject or self.pages)

    def template_abspath(self) -> str:
        """template_path resolved against the spec file's directory."""
        if os.path.isabs(self.template_path):
            return self.template_path
        base = os.path.dirname(self.source_path) if self.source_path else ""
        return os.path.abspath(os.path.join(base, self.template_path))


# ------------------------------------------------------------------ YAML loading
