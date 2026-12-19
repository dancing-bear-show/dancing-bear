"""Base machinery for the typed resume schema: ``_Item`` and its helpers.

``_Item`` supplies the exact round-trip bookkeeping (``extra``, ``_present``,
``_order``) and generic ``from_dict``/``to_dict`` shared by every schema
dataclass; see :mod:`resume.schema` for the round-trip contract.

Advisory shape warnings are logged under the public logger name
``resume.schema`` (not this module's ``__name__``) so existing log filters and
``assertLogs("resume.schema")`` keep working.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, fields
from typing import Any, ClassVar

__all__ = [
    # Exported because the render path dispatches on it: the section renderers
    # need "is this a schema item or a raw dict?" to tell typed sections apart
    # from the deliberately-untyped ``teaching``.
    "_Item",
]

_logger = logging.getLogger("resume.schema")

# Marker prefix recording which alternate spelling a field arrived under, so
# to_dict can replay the original key rather than the canonical one.
_ALIAS_MARK = "@"


def _warn(msg: str, *args: Any) -> None:
    """Report an advisory shape violation. Never raises."""
    _logger.warning(msg, *args)


@dataclass
class _Item:
    """Base for every schema dataclass: exact round-trip bookkeeping.

    Subclasses declare their fields normally. This base supplies the shared
    ``extra``/``_present`` machinery plus generic ``from_dict``/``to_dict``.
    """

    #: Unknown keys preserved verbatim.
    extra: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    #: Declared field names present in the source dict, plus alias markers.
    _present: set[str] = field(default_factory=set, repr=False, compare=False)
    #: Input key order, replayed by to_dict so a save does not reshuffle the file.
    _order: list[str] = field(default_factory=list, repr=False, compare=False)

    #: Field names that are bookkeeping, not part of the on-disk shape.
    _INTERNAL: ClassVar[frozenset[str]] = frozenset({"extra", "_present", "_order"})
    #: Alternate input spellings, keyed by canonical field name.
    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {}

    @classmethod
    def _declared(cls) -> list[str]:
        """Field names that participate in the on-disk shape."""
        return [f.name for f in fields(cls) if f.name not in cls._INTERNAL]

    @classmethod
    def _primary_field(cls) -> str:
        """The field a bare string maps onto. Subclasses override as needed."""
        declared = cls._declared()
        return declared[0] if declared else ""

    @classmethod
    def _convert(cls, name: str, value: Any) -> Any:
        """Hook for per-field conversion of nested structures."""
        return value

    @classmethod
    def from_dict(cls, data: Any) -> Any:
        """Build an instance from a raw dict, preserving unknown keys.

        A non-dict input is tolerated: a bare string is read as the item's
        primary text field, anything else warns and yields defaults.
        """
        if not isinstance(data, dict):
            return cls._from_scalar(data)

        kwargs: dict[str, Any] = {}
        present: set[str] = set()
        consumed: set[str] = set()

        for name in cls._declared():
            key = cls._match_key(data, name)
            if key is None:
                continue
            kwargs[name] = cls._convert(name, data[key])
            present.add(name)
            consumed.add(key)
            if key != name:
                present.add(f"{_ALIAS_MARK}{name}={key}")

        extra = {k: v for k, v in data.items() if k not in consumed}
        return cls(extra=extra, _present=present, _order=list(data), **kwargs)

    @classmethod
    def _match_key(cls, data: dict[str, Any], name: str) -> str | None:
        """The input key supplying ``name``, honouring alternate spellings."""
        for key in cls._ALIASES.get(name, (name,)):
            if key in data:
                return key
        return None

    @classmethod
    def _from_scalar(cls, data: Any) -> Any:
        """Coerce a non-dict input into this item type, advisory-warning."""
        primary = cls._primary_field()
        if isinstance(data, str) and primary:
            kwargs: dict[str, Any] = {primary: data}
            return cls(_present={primary}, **kwargs)
        if data is not None:
            _warn(
                "%s: expected dict, got %s; using defaults",
                cls.__name__,
                type(data).__name__,
            )
        return cls()

    def to_dict(self) -> dict[str, Any]:
        """Inverse of :meth:`from_dict`, key-for-key and in input key order.

        Order is preserved because these documents are saved back as JSON/YAML;
        emitting declaration order instead would reshuffle a hand-maintained
        file and turn a no-op save into a whole-file diff.
        """
        emitted = {
            self._replayed_key(name): _emit(getattr(self, name))
            for name in self._declared()
            if name in self._present
        }
        emitted.update(self.extra)

        out = {key: emitted.pop(key) for key in self._order if key in emitted}
        # Fields set after construction have no recorded position; append them.
        out.update(emitted)
        return out

    def _replayed_key(self, name: str) -> str:
        """The original input spelling for a canonical field name."""
        prefix = f"{_ALIAS_MARK}{name}="
        for marker in self._present:
            if marker.startswith(prefix):
                return marker[len(prefix) :]
        return name


def _emit(value: Any) -> Any:
    """Recursively convert nested schema objects back to plain data."""
    if isinstance(value, _Item):
        return value.to_dict()
    if isinstance(value, list):
        return [_emit(v) for v in value]
    return value


def _as_items(value: Any, cls: type[_Item], label: str) -> list[Any]:
    """Convert a raw list into typed items, advisory-warning on a non-list.

    Bare strings are upgraded into items via ``_from_scalar`` -- this is the
    legacy ``bullets: list[str]`` path.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        _warn("%s: expected list, got %s; ignoring", label, type(value).__name__)
        return []
    return [cls.from_dict(v) for v in value]
