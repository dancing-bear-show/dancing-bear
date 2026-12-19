"""Fill file: values for one form instance.

Fill files are read with a SafeLoader subclass that resolves every untagged
scalar as ``str``, exactly as written, so YAML 1.1 implicit typing cannot
corrupt identifiers (``01234567``, ``1:20``, ``no``). Fill values are
sensitive: nothing here logs, reprs or echoes them.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from .spec_model import FORM_ID_RE, safe_key, spec_error, yaml_syntax_error

_STR_TAG = "tag:yaml.org,2002:str"
_IMPLICIT_STR_TAG = (
    "!forms.implicit-str"  # given to every untagged scalar; an explicit !!str keeps _STR_TAG
)
_PLAIN_TAGS = frozenset({_IMPLICIT_STR_TAG, "tag:yaml.org,2002:map", "tag:yaml.org,2002:seq"})
_TOP_KEYS = ("form", "values", "tables", "attachments")


@lru_cache(maxsize=1)
def str_loader_class() -> Any:
    """The StrLoader class (built on first use so yaml is imported lazily)."""
    import yaml

    class StrLoader(yaml.SafeLoader):
        """Resolves every untagged scalar as str; explicit tags are rejected by the caller."""

        def resolve(self, kind: Any, value: Any, implicit: Any) -> str:
            if kind is yaml.ScalarNode:
                return _IMPLICIT_STR_TAG
            return super().resolve(kind, value, implicit)

    StrLoader.add_constructor(_IMPLICIT_STR_TAG, StrLoader.construct_yaml_str)
    return StrLoader


@lru_cache(maxsize=1)
def _typing_loader() -> Any:
    """A stock SafeLoader used only to ask what YAML 1.1 would have typed a plain scalar as."""
    import yaml

    return yaml.SafeLoader("")


def _would_be_typed(text: str) -> bool:
    import yaml

    tag = _typing_loader().resolve(yaml.ScalarNode, text, (True, False))
    return tag != _STR_TAG


def _check_scalar(node: Any, path: str, unquoted: list[str]) -> None:
    """Record a plain (unquoted) scalar that YAML 1.1 would have typed; empty is 'missing'."""
    if node.style is None and node.value != "" and _would_be_typed(node.value):
        unquoted.append(path)


def _walk_mapping(node: Any, path: str, unquoted: list[str], seen: set[int]) -> None:
    from yaml.nodes import ScalarNode

    for key_node, value_node in node.value:
        # the path reaches reports (W_UNQUOTED_VALUE, E_FILL): name-shaped keys only
        key = safe_key(str(key_node.value)) if isinstance(key_node, ScalarNode) else "?"
        _walk(key_node, path, [], seen)
        _walk(value_node, f"{path}.{key}" if path else key, unquoted, seen)


def _walk(node: Any, path: str, unquoted: list[str], seen: set[int]) -> None:
    """Reject explicit tags; record plain scalars YAML 1.1 would have typed."""
    from yaml.nodes import MappingNode, ScalarNode, SequenceNode

    if id(node) in seen:
        return
    seen.add(id(node))
    if node.tag not in _PLAIN_TAGS:
        raise spec_error(path or "fill", "explicit_tag", "E_FILL")
    if isinstance(node, ScalarNode):
        _check_scalar(node, path, unquoted)
    elif isinstance(node, MappingNode):
        _walk_mapping(node, path, unquoted, seen)
    elif isinstance(node, SequenceNode):
        for i, child in enumerate(node.value):
            _walk(child, f"{path}[{i + 1}]", unquoted, seen)


def _load_document(text: str) -> tuple[Any, list[str]]:
    import yaml

    loader = str_loader_class()(text)
    unquoted: list[str] = []
    try:
        node = loader.get_single_node()
        if node is None:
            return None, unquoted
        _walk(node, "", unquoted, set())
        return loader.construct_document(node), unquoted
    except yaml.YAMLError as exc:
        raise yaml_syntax_error("E_FILL", exc) from None
    finally:
        loader.dispose()


@dataclass(repr=False)
class FillFile:
    """A parsed fill file. Holds values: treat as sensitive; never log or repr."""

    form: str
    values: dict[str, object]
    tables: dict[str, list[dict[str, object]]]
    attachments: list[str]
    extra_keys: list[str]
    base_dir: str
    source_path: str
    unquoted: list[str] = field(default_factory=list)

    def attachment_paths(self) -> list[str]:
        """Absolute attachment paths, in order."""
        out = []
        for a in self.attachments:
            p = os.path.expanduser(a)
            out.append(p if os.path.isabs(p) else os.path.abspath(os.path.join(self.base_dir, p)))
        return out

    def __repr__(self) -> str:
        rows = sum(len(v) for v in self.tables.values())
        return f"FillFile(form={self.form}, {len(self.values)} values, {rows} table rows)"


def _mapping(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key)
    if value is None or value == "":
        return {}
    if not isinstance(value, dict):
        raise spec_error(key, "not_a_mapping", "E_FILL")
    return value


def _rows(raw: Any, table: str) -> list[dict[str, object]]:
    if raw is None or raw == "":
        return []
    path = f"tables.{table}"
    if not isinstance(raw, list):
        raise spec_error(path, "not_a_list", "E_FILL")
    rows = []
    for i, row in enumerate(raw):
        if not isinstance(row, dict):
            raise spec_error(f"{path}[{i + 1}]", "not_a_mapping", "E_FILL")
        rows.append(dict(row))
    return rows


def _attachments(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    if not isinstance(raw, list):
        raise spec_error("attachments", "not_a_list", "E_FILL")
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, str) or not item:
            raise spec_error(f"attachments[{i + 1}]", "bad_type", "E_FILL")
        out.append(item)
    return out


def parse_fill(text: str, base_dir: str = "", source_path: str = "") -> FillFile:
    """Parse fill text; raises SpecError(code='E_FILL')."""
    data, unquoted = _load_document(text)
    if not isinstance(data, dict):
        raise spec_error("fill", "not_a_mapping", "E_FILL")
    form = data.get("form")
    if not isinstance(form, str) or form == "":
        raise spec_error("form", "missing_key", "E_FILL")
    if not re.fullmatch(FORM_ID_RE, form):
        raise spec_error("form", "bad_form_id", "E_FILL")
    tables_raw = _mapping(data, "tables")
    return FillFile(
        form=form,
        values=dict(_mapping(data, "values")),
        tables={name: _rows(rows, name) for name, rows in tables_raw.items()},
        attachments=_attachments(data.get("attachments")),
        extra_keys=[k for k in data if k not in _TOP_KEYS],
        base_dir=base_dir,
        source_path=source_path,
        unquoted=unquoted,
    )


def load_fill(path: str | os.PathLike[str]) -> FillFile:
    """Read and parse a fill file; unreadable files raise SpecError(E_FILL)."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise spec_error("fill", "unreadable", "E_FILL") from None
    absolute = os.path.abspath(p)
    return parse_fill(text, os.path.dirname(absolute), absolute)
