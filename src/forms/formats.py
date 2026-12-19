"""Parse and render fill values per field kind.

Every fill value arrives as a string. Errors are FormatError with a fixed
message and an enum-word ``reason``; the value is never echoed.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Context, Decimal, InvalidOperation, localcontext

from .spec_model import FieldSpec

_MONEY_RE = re.compile(r"-?(\d+)(?:\.(\d+))?")
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_TRUE = frozenset({"true", "yes"})
_FALSE = frozenset({"false", "no"})
_MAX_NUMBER_CHARS = 40
# Money is bounded to 24 digits in total (integer plus fractional): far past any
# claim amount, and small enough that every Decimal operation below is exact.
_MAX_MONEY_DIGITS = 24
# Sums and differences of bounded operands carry at most 24 integer + 24
# fractional digits plus a few for the row count; 64 never rounds them.
_SUM_PRECISION = 64
_WIDE = "W"


class FormatError(ValueError):
    """A value does not parse for its kind. str(exc) is a fixed message."""

    code = "E_BAD_VALUE"

    def __init__(self, reason: str = "format") -> None:
        self.reason = reason
        super().__init__("value does not parse")


# ------------------------------------------------------------------ parsers


def parse_bool(raw: str) -> bool:
    """true/false/yes/no, case-insensitive."""
    key = raw.strip().casefold()
    if key in _TRUE:
        return True
    if key in _FALSE:
        return False
    raise FormatError("format")


def parse_integer(raw: str) -> int:
    """Base-10 ASCII digits only."""
    if not (raw.isascii() and raw.isdigit()) or len(raw) > _MAX_NUMBER_CHARS:
        raise FormatError("format")
    return int(raw)


def parse_date(raw: str) -> date:
    """ISO YYYY-MM-DD."""
    m = _DATE_RE.fullmatch(raw.strip())
    if m is None:
        raise FormatError("format")
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise FormatError("format") from None


def parse_money(raw: str, spec_field: FieldSpec) -> Decimal:
    """Decimal from text; never rounds. Extra fractional digits or a stray sign are errors."""
    text = raw.strip()
    m = _MONEY_RE.fullmatch(text)
    if m is None or len(text) > _MAX_NUMBER_CHARS or not text.isascii():
        raise FormatError("format")
    if len(m.group(2) or "") > spec_field.decimals:
        raise FormatError("decimals")
    if len(m.group(1)) + len(m.group(2) or "") > _MAX_MONEY_DIGITS:
        raise FormatError("format")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise FormatError("format") from None
    if value < 0 and not spec_field.allow_negative:
        raise FormatError("negative")
    return value.copy_abs() if value == 0 else value


def exact_context() -> Context:
    """Decimal context wide enough that sums of parsed money never round."""
    return Context(prec=_SUM_PRECISION)


# ------------------------------------------------------------------ renderers


def _group(digits: str, sep: str) -> str:
    return f"{int(digits):,}".replace(",", sep) if sep and digits.isdigit() else digits


def _money_parts(value: Decimal, f: FieldSpec) -> tuple[str, str, bool]:
    """(integer digits, fractional digits, negative) of a parsed amount."""
    quant = Decimal(1).scaleb(-f.decimals)
    # quantize raises InvalidOperation when the result needs more digits than the
    # context holds; size it from the bounded input and the spec's decimals.
    with localcontext(Context(prec=_MAX_MONEY_DIGITS + f.decimals + 2)):
        q = abs(value).quantize(quant)
    int_part, _, frac = f"{q:f}".partition(".")
    return int_part, frac, value < 0


def _render_money(value: Decimal, f: FieldSpec) -> list[tuple[str | None, str]]:
    int_part, frac, neg = _money_parts(value, f)
    grouped = _group(int_part, f.thousands)
    if f.split == "dollars_cents":
        sign = "-" if neg else ""
        return [("dollars", f"{sign}{f.symbol}{grouped}"), ("cents", frac)]
    body = f"{f.symbol}{grouped}" + (f".{frac}" if f.decimals > 0 else "")
    if neg:
        body = f"({body})" if f.negative == "paren" else f"-{body}"
    return [(None, body)]


def _date_text(d: date, f: FieldSpec) -> str:
    return f.sep.join(_date_parts(d, f)[p] for p in _order_parts(f.order))


def _order_parts(order: str) -> tuple[str, ...]:
    return {
        "ymd": ("year", "month", "day"),
        "dmy": ("day", "month", "year"),
        "mdy": ("month", "day", "year"),
    }[order]


def _date_parts(d: date, f: FieldSpec) -> dict[str, str]:
    year = f"{d.year:04d}" if f.year == 4 else f"{d.year % 100:02d}"
    return {"year": year, "month": f"{d.month:02d}", "day": f"{d.day:02d}"}


def _check_text(raw: str, f: FieldSpec) -> str:
    if any(unicodedata.category(c) == "Cc" for c in raw):
        raise FormatError("format")
    if f.max_len is not None and len(raw) > f.max_len:
        raise FormatError("max_len")
    return raw


def _split_parts(raw: str, f: FieldSpec) -> list[tuple[str | None, str]]:
    text = raw.replace("-", "").replace(" ", "")
    widths = f.widths or ()
    if len(text) != sum(widths):
        raise FormatError("length")
    ok = text.isascii() and (text.isdigit() if f.charset == "digits" else text.isalnum())
    if not ok:
        raise FormatError("charset")
    out: list[tuple[str | None, str]] = []
    pos = 0
    for k, w in enumerate(widths):
        out.append((str(k + 1), text[pos : pos + w]))
        pos += w
    return out


def _format_comb(raw: str, f: FieldSpec) -> str:
    text = raw.strip()
    if not (text.isascii() and text.isalnum()):
        raise FormatError("charset")
    if len(text) > (f.length or 0):
        raise FormatError("length")
    return text.rjust(f.length or 0) if f.align == "right" else text


def format_value(spec_field: FieldSpec, raw: str) -> list[tuple[str | None, str]]:
    """Parse + render a value as [(part_or_None, text)]. Raises FormatError."""
    f = spec_field
    kind = f.kind
    if kind == "text":
        return [(None, _check_text(raw, f))]
    if kind == "money":
        return _render_money(parse_money(raw, f), f)
    if kind == "integer":
        return [(None, str(parse_integer(raw)))]
    if kind == "date":
        return [(None, _date_text(parse_date(raw), f))]
    if kind == "date-split":
        parts = _date_parts(parse_date(raw), f)
        return [(p, parts[p]) for p in f.parts]
    if kind == "split":
        return _split_parts(raw, f)
    if kind == "comb":
        return [(None, _format_comb(raw, f))]
    if kind == "choice":
        key = raw.strip()
        if key not in (f.options or {}):
            raise FormatError("option")
        return [(None, key)]
    return [(None, "true" if parse_bool(raw) else "false")]


def canonical(spec_field: FieldSpec, raw: str) -> str:
    """Comparable text for a value of this kind (used for required_if)."""
    kind = spec_field.kind
    if kind == "checkbox":
        return "true" if parse_bool(raw) else "false"
    if kind == "choice":
        key = raw.strip()
        if key not in (spec_field.options or {}):
            raise FormatError("option")
        return key
    if kind in ("date", "date-split"):
        return parse_date(raw).isoformat()
    if kind == "money":
        return format(parse_money(raw, spec_field).normalize(), "f")
    if kind == "integer":
        return str(parse_integer(raw))
    return raw


def typed_value(spec_field: FieldSpec, raw: str) -> Decimal | int | date | bool | str:
    """Parsed value for rule arithmetic and comparison."""
    kind = spec_field.kind
    if kind == "money":
        return parse_money(raw, spec_field)
    if kind == "integer":
        return parse_integer(raw)
    if kind in ("date", "date-split"):
        return parse_date(raw)
    if kind == "checkbox":
        return parse_bool(raw)
    return raw


# ------------------------------------------------------------------ worst case


def worst_case(spec_field: FieldSpec) -> list[tuple[str | None, str]]:
    """Worst-case rendered text per part for preflight overflow checks.

    text without max_len returns [] (the caller emits W_NO_MAX_LEN); comb
    returns ``length`` wide glyphs (the caller compares per-cell width);
    choice and checkbox return [].
    """
    f = spec_field
    kind = f.kind
    if kind == "text":
        return [(None, _WIDE * f.max_len)] if f.max_len else []
    if kind == "money":
        return _worst_money(f)
    if kind == "integer":
        return [(None, "0" * f.max_digits)]
    if kind == "date":
        return [(None, f.sep.join(_zero_parts(f)[p] for p in _order_parts(f.order)))]
    if kind == "date-split":
        zeros = _zero_parts(f)
        return [(p, zeros[p]) for p in f.parts]
    if kind == "split":
        fill = "0" if f.charset == "digits" else _WIDE
        return [(str(k + 1), fill * w) for k, w in enumerate(f.widths or ())]
    if kind == "comb":
        return [(None, _WIDE * (f.length or 0))]
    return []


def _zero_parts(f: FieldSpec) -> dict[str, str]:
    return {"year": "0" * f.year, "month": "00", "day": "00"}


def _worst_money(f: FieldSpec) -> list[tuple[str | None, str]]:
    int_part = _group("9" * f.max_digits, f.thousands).replace("9", "0")
    sign = f.allow_negative
    if f.split == "dollars_cents":
        return [("dollars", ("-" if sign else "") + f.symbol + int_part), ("cents", "00")]
    body = f.symbol + int_part + ("." + "0" * f.decimals if f.decimals > 0 else "")
    if sign:
        body = f"({body})" if f.negative == "paren" else f"-{body}"
    return [(None, body)]
