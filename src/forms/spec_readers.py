"""Spec YAML loading and typed value readers (no spec dataclasses built here)."""

from __future__ import annotations

import re
from typing import Any

from .spec_model import did_you_mean, spec_error, yaml_syntax_error

_STR_VALUE_KEYS = frozenset(
    {"form", "path", "sha256", "match", "pdf", "kind", "on", "label", "thousands", "symbol",
     "sep", "is", "prefix", "order", "charset", "align", "negative", "split", "unused_slots",
     "when", "field", "equals", "a", "b", "of", "minus", "ignore", "slot_pdf", "parts"}
)  # fmt: skip
_STR_MAPPING_KEYS = frozenset({"part_pdf"})
_STR_TAG = "tag:yaml.org,2002:str"
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")
_WIDTH_FORM_RE = re.compile(r"([nif]):0([1-9])")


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
