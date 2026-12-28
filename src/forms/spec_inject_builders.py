"""Builders turning raw ``inject:`` mappings into InjectSpec entries."""

from __future__ import annotations

import math
from typing import Any, cast

from .spec_builders import _enum, _get
from .spec_model import InjectSpec, Rect, spec_error
from .spec_readers import _as_bool, _as_int, _as_list, _as_mapping, _check_keys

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
