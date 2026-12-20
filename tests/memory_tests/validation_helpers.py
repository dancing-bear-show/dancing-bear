"""Shared builders for the memory validation test modules."""

from __future__ import annotations

from pathlib import Path

from memory.models import MemoryStore
from tests.memory_tests.fixtures import make_store

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_memory(tmp_path: Path, slug: str, content: str):
    from memory.parser import parse_memory_file

    f = tmp_path / f"{slug}.md"
    f.write_text(content, encoding="utf-8")
    return parse_memory_file(f, project_slug="test-slug")


def _make_store(
    tmp_path: Path,
    memories=(),
    non_memory_files=(),
    index_entries=(),
    index_path: str | None = None,
) -> MemoryStore:
    return make_store(
        root=str(tmp_path),
        memories=tuple(memories),
        non_memory_files=tuple(non_memory_files),
        index_path=index_path,
        index_entries=tuple(index_entries),
    )
