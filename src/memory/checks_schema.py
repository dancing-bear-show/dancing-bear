"""Frontmatter schema-conformance checks for the memory catalog."""

from __future__ import annotations

from pathlib import Path

from core.text_utils import slugify
from memory.check_types import CheckResult, _CheckContext
from memory.models import MemoryStore, SchemaShape
from memory.parser import normalize_slug


def _check_schema_no_frontmatter(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    return tuple(
        CheckResult(
            check_id="schema-no-frontmatter",
            severity="warn",
            target=name,
            message=f"'{Path(name).name}' has no --- frontmatter block",
            fixable=True,
        )
        for name in store.non_memory_files
        if _shape_of_path(name) == SchemaShape.NO_FRONTMATTER
    )


_UNPARSEABLE_ERRORS = (TypeError, ValueError, OSError)  # ValueError covers UnicodeDecodeError


def _shape_of_path(path_str: str) -> SchemaShape | None:
    # non_memory_files stores raw paths; re-derive shape cheaply by reading
    # the file's own leading bytes rather than re-parsing the whole memory.
    # None for a missing file or one whose frontmatter cannot be parsed
    # (non-mapping YAML, non-UTF-8); schema-unparseable reports those.
    from memory.parser import parse_frontmatter

    path = Path(path_str)
    if not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8") as f:
            head = f.read(4096)
        return parse_frontmatter(head if head.startswith("---") else "").shape
    except _UNPARSEABLE_ERRORS:
        return None


def _check_schema_unparseable(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    from memory.parser import parse_frontmatter

    results = []
    for name in store.non_memory_files:
        path = Path(name)
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
            parse_frontmatter(text if text.startswith("---") else "")
        except _UNPARSEABLE_ERRORS:
            results.append(
                CheckResult(
                    check_id="schema-unparseable",
                    severity="warn",
                    target=path.name,
                    message=f"'{path.name}' frontmatter is not a mapping or the file is not UTF-8",
                    fixable=False,
                )
            )
    return tuple(results)


def _is_unterminated_file(path_str: str) -> bool:
    try:
        text = Path(path_str).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return _has_unterminated_frontmatter(text)


def _check_schema_missing_type(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    return tuple(
        CheckResult(
            check_id="schema-missing-type",
            severity="warn",
            target=m.slug,
            message=f"'{m.slug}.md' has frontmatter but no type in either dialect",
            fixable=not _is_unterminated_file(m.path),
        )
        for m in store.memories
        if m.frontmatter.shape != SchemaShape.NO_FRONTMATTER and m.frontmatter.type is None
    )


def _check_schema_ambiguous(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    results = []
    for m in store.memories:
        node_type_ok = m.frontmatter.node_type == "memory"
        has_why_how = bool(m.why or m.how_to_apply)
        has_name_desc = bool(m.frontmatter.name or m.frontmatter.description)
        if not node_type_ok and not has_why_how and not has_name_desc:
            results.append(
                CheckResult(
                    check_id="schema-ambiguous",
                    severity="warn",
                    target=m.slug,
                    message=f"'{m.slug}.md' passes is_memory but lacks node_type, Why/How-to-apply, and name/description",
                    fixable=False,
                )
            )
    return tuple(results)


def _check_schema_flat_dialect(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    return tuple(
        CheckResult(
            check_id="schema-flat-dialect",
            severity="info",
            target=m.slug,
            message=f"'{m.slug}.md' uses the flat dialect (drift metric, not a defect)",
            fixable=False,
        )
        for m in store.memories
        if m.frontmatter.shape == SchemaShape.FLAT
    )


def _check_schema_unknown_key(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    return tuple(
        CheckResult(
            check_id="schema-unknown-key",
            severity="info",
            target=m.slug,
            message=f"'{m.slug}.md' has {len(m.frontmatter.unknown_keys)} unrecognized frontmatter key(s), preserved via unknown_keys",
            fixable=False,
        )
        for m in store.memories
        if m.frontmatter.unknown_keys
    )


def _check_schema_name_slug_mismatch(
    store: MemoryStore,
    ctx: _CheckContext,  # NOSONAR - ctx is required by the Check registry signature
) -> tuple[CheckResult, ...]:
    results = []
    for m in store.memories:
        if not m.frontmatter.name:
            continue
        expected_slug = slugify(m.frontmatter.name)
        # A "<type>-" filename prefix is a naming convention, not a mismatch.
        accepted = {expected_slug}
        if m.frontmatter.type is not None:
            accepted.add(f"{m.frontmatter.type.value}_{expected_slug}")
        if expected_slug and normalize_slug(m.slug) not in accepted:
            results.append(
                CheckResult(
                    check_id="schema-name-slug-mismatch",
                    severity="info",
                    target=m.slug,
                    message=f"frontmatter name '{m.frontmatter.name}' does not slugify to filename '{m.slug}'",
                    fixable=False,
                )
            )
    return tuple(results)


def _has_unterminated_frontmatter(text: str) -> bool:
    if not text.startswith("---"):
        return False
    return not any(line.strip() == "---" for line in text.split("\n")[1:])
