"""Repairs applied by ``run_checks(fix=True)`` for the fixable memory checks."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from core.fileutil import atomic_write_text
from memory.check_types import CheckResult
from memory.checks_schema import _has_unterminated_frontmatter
from memory.index import append_entry, merge_duplicate_sections, remove_entry
from memory.models import MemoryStore, MemoryType

# Shared with memory.validation (the --fix dispatch) and the tests.
__all__ = ["_FIXERS", "_rewrite_frontmatter_type", "_write_backup"]

_ARCHIVE_DIRNAME = "_archive"


_TYPE_PREFIX_TO_MEMORY_TYPE = {
    "feedback": MemoryType.FEEDBACK,
    "project": MemoryType.PROJECT,
    "reference": MemoryType.REFERENCE,
    "user": MemoryType.USER,
}


def _apply_fix_index_orphan(store: MemoryStore, findings: tuple[CheckResult, ...]) -> None:
    if not store.index_path:
        return
    by_slug = {m.slug: m for m in store.memories}
    for finding in findings:
        if finding.check_id == "index-orphan" and finding.target in by_slug:
            append_entry(store.index_path, by_slug[finding.target])


def _apply_fix_index_dangling(store: MemoryStore, findings: tuple[CheckResult, ...]) -> None:
    if not store.index_path:
        return
    for finding in findings:
        if finding.check_id == "index-dangling":
            remove_entry(store.index_path, finding.target)


def _apply_fix_index_duplicate_section(
    store: MemoryStore, findings: tuple[CheckResult, ...]
) -> None:
    if not store.index_path:
        return
    if any(f.check_id == "index-duplicate-section" for f in findings):
        merge_duplicate_sections(store.index_path)


def _apply_fix_schema_missing_type(store: MemoryStore, findings: tuple[CheckResult, ...]) -> None:
    by_slug = {m.slug: m for m in store.memories}
    for finding in findings:
        if finding.check_id != "schema-missing-type" or not finding.fixable:
            continue
        memory = by_slug.get(finding.target)
        if memory is None:
            continue
        prefix = re.split(r"[_-]", memory.slug, maxsplit=1)[0]
        inferred = _TYPE_PREFIX_TO_MEMORY_TYPE.get(prefix)
        if inferred is None:
            continue
        _rewrite_frontmatter_type(Path(memory.path), inferred)


def _free_archive_path(archive_dir: Path, name: str) -> Path:
    """``archive_dir/name``, or ``<stem>.<n><suffix>`` when that already exists."""
    candidate = archive_dir / name
    if not (candidate.exists() or candidate.is_symlink()):
        return candidate
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 1
    while True:
        candidate = archive_dir / f"{stem}.{n}{suffix}"
        if not (candidate.exists() or candidate.is_symlink()):
            return candidate
        n += 1


def _apply_fix_schema_no_frontmatter(store: MemoryStore, findings: tuple[CheckResult, ...]) -> None:
    for finding in findings:
        if finding.check_id != "schema-no-frontmatter":
            continue
        src = Path(finding.target)
        if not src.is_file():
            continue
        archive_dir = src.parent / _ARCHIVE_DIRNAME
        archive_dir.mkdir(exist_ok=True)
        _write_backup(src)
        dest = _free_archive_path(archive_dir, src.name)
        # Atomic write + unlink instead of shutil.move: never overwrites an
        # existing archive entry and never leaves a half-written destination.
        atomic_write_text(dest, src.read_text(encoding="utf-8"), refuse_symlink=True)
        src.unlink()


def _write_backup(path: Path) -> None:
    # NOSONAR - path is memory.path/finding.target from a store already
    # discovered and parsed by discover_stores() off local disk, not an
    # HTTP-sourced value; write targets the same file's own .bak sibling.
    backup_path = path.with_suffix(path.suffix + ".bak")
    if backup_path.is_symlink():
        # Replace the link itself; writing through it would clobber its target.
        backup_path.unlink()
    backup_path.write_bytes(path.read_bytes())  # NOSONAR - see above


def _metadata_child_indent(lines: list[str], metadata_idx: int, end_idx: int) -> str:
    """Indent of the first child line under ``metadata:``; two spaces if none."""
    for line in lines[metadata_idx + 1 : end_idx]:
        stripped = line.lstrip()
        if stripped and len(stripped) < len(line):
            return line[: len(line) - len(stripped)]
        if stripped:
            break
    return "  "


def _rewrite_frontmatter_type(path: Path, memory_type: MemoryType) -> bool:
    """Add ``type`` to a memory's frontmatter; True when the file was changed.

    Leaves an unterminated frontmatter block untouched (returns False) rather
    than prepending a second block. A ``.bak`` is written before any change.
    """
    # NOSONAR - path is memory.path from a store already discovered and
    # parsed by discover_stores() off local disk, not an HTTP-sourced value.
    text = path.read_text(encoding="utf-8")
    if _has_unterminated_frontmatter(text):
        return False
    if text.startswith("---"):
        lines = text.split("\n")
        closing_idx = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
        # Detect nested dialect by presence of 'metadata:' line
        metadata_idx = next(
            (i for i in range(1, closing_idx) if lines[i].strip() == "metadata:"),
            None,
        )
        if metadata_idx is not None:
            indent = _metadata_child_indent(lines, metadata_idx, closing_idx)
            lines.insert(metadata_idx + 1, f"{indent}type: {memory_type.value}")
        else:
            lines.insert(closing_idx, f"type: {memory_type.value}")
        new_text = "\n".join(lines)
    else:
        new_text = f"---\ntype: {memory_type.value}\n---\n\n{text}"
    _write_backup(path)
    atomic_write_text(path, new_text)
    return True


_FIXERS: dict[str, Callable[[MemoryStore, tuple[CheckResult, ...]], None]] = {
    "index-orphan": _apply_fix_index_orphan,
    "index-dangling": _apply_fix_index_dangling,
    "index-duplicate-section": _apply_fix_index_duplicate_section,
    "schema-missing-type": _apply_fix_schema_missing_type,
    "schema-no-frontmatter": _apply_fix_schema_no_frontmatter,
}
