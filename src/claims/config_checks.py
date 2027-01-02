"""Primitive validators for the claims config: each returns a value or raises ConfigError."""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError


def fail(path: Path, where: str, msg: str) -> ConfigError:
    return ConfigError(f"{path}: {where}: {msg}")


def as_mapping(path: Path, where: str, value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise fail(path, where, f"expected a mapping, got {type(value).__name__}")
    unknown = sorted(str(k) for k in value if k not in allowed)
    if unknown:
        raise fail(path, where, f"unknown key(s): {', '.join(unknown)}")
    return value


def as_str(path: Path, where: str, value: Any, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        hint = " (quote it in YAML)" if isinstance(value, int | float) else ""
        raise fail(path, where, f"expected a non-empty string{hint}")
    return value


def as_date(path: Path, where: str, value: Any, *, required: bool) -> date | None:
    if value in (None, "") and not required:
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise fail(path, where, f"expected a YYYY-MM-DD date, got {value!r}")


def as_number(path: Path, where: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise fail(path, where, f"expected a number, got {value!r}")
    return float(value)


def as_patterns(path: Path, where: str, value: Any) -> tuple[re.Pattern[str], ...]:
    if not isinstance(value, list) or not value:
        raise fail(path, where, "expected a non-empty list of regexes")
    out = []
    for i, pat in enumerate(value):
        pat = as_str(path, f"{where}[{i}]", pat)
        try:
            out.append(re.compile(pat, re.I))
        except re.error as exc:
            raise fail(path, f"{where}[{i}]", f"invalid regex {pat!r}: {exc}") from exc
    return tuple(out)


def resolve_path(base: Path, value: str) -> Path:
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else base / p


def as_folder_name(path: Path, where: str, value: Any) -> str:
    """One plain folder name (no separators, not . or ..), or "" when unset."""
    if value is None:
        return ""
    name = as_str(path, where, value).strip()
    if name in (".", "..") or "/" in name or "\\" in name:
        raise fail(path, where, "expected a plain folder name")
    return name


def as_str_mapping(path: Path, where: str, raw: Any) -> dict[str, str]:
    """A mapping of name -> string; values must be quoted strings in YAML."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise fail(path, where, "expected a mapping of name -> string")
    return {
        as_str(path, where, k): as_str(path, f"{where}.{k}", v, required=False)
        for k, v in raw.items()
    }


def positive_number(path: Path, where: str, value: Any, default: float) -> float:
    if value is None:
        return default
    n = as_number(path, where, value)
    if n <= 0:
        raise fail(path, where, "must be > 0")
    return n


def as_str_list(path: Path, where: str, value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not value:
        raise fail(path, where, "expected a non-empty list of strings")
    return tuple(as_str(path, f"{where}[{i}]", v).strip() for i, v in enumerate(value))
