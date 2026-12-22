"""Shared store and bundle helpers for the memory import/export CLI tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from memory.bundle import serialize_bundle
from memory.discovery import load_store
from memory.models import MemoryBundle, MemoryStore
from tests.memory_tests.fixtures import SLUG_MAIN

__all__ = ["_requires_symlinks", "_store_from_slug", "_store_with_index", "_write_bundle_file"]


# ---------------------------------------------------------------------------
# Symlink support check (platform guard)
# ---------------------------------------------------------------------------


def _symlinks_supported() -> bool:
    try:
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "src.txt")
            lnk = os.path.join(d, "lnk.txt")
            with open(src, "w") as f:
                f.write("x")
            os.symlink(src, lnk)
        return True
    except (OSError, NotImplementedError):
        return False


_requires_symlinks = unittest.skipUnless(
    _symlinks_supported(), "symlinks not supported on this platform"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _store_from_slug(projects_root: Path, slug: str = SLUG_MAIN) -> MemoryStore:
    return load_store(slug, projects_root=projects_root)


def _write_bundle_file(tmp_path: Path, bundle: MemoryBundle, *, fmt: str = "yaml") -> Path:
    content = serialize_bundle(bundle, fmt=fmt)
    path = tmp_path / f"bundle.{fmt}"
    path.write_text(content, encoding="utf-8")
    return path


def _store_with_index(
    tmp_path: Path, slug: str = "-Users-alice-code-indexed-project"
) -> MemoryStore:
    """Build a store whose memory/ dir has a MEMORY.md, so index_path is set."""
    projects_dir = tmp_path / "indexed_projects"
    memory_dir = projects_dir / slug / "memory"
    memory_dir.mkdir(parents=True)
    (memory_dir / "MEMORY.md").write_text("# Memory Index\n", encoding="utf-8")
    return load_store(slug, projects_root=projects_dir)
