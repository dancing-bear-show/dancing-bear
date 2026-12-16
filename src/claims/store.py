"""Import downloaded claim statement PDFs into the statements directory.

Files are deduped by content hash, so re-running an import over the same
downloads folder copies nothing. Two different files that describe the same
statement (a re-download the insurer re-rendered) are caught later, when
reconcile dedupes by statement identity.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path

STATEMENT_GLOB = "Claim Statement*.pdf"
PDF_MAGIC = b"%PDF"
_CHUNK = 1 << 16


@dataclass
class ImportResult:
    imported: list[str] = field(default_factory=list)
    duplicate: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    dest: str = ""
    dry_run: bool = False


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _is_pdf(path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    with path.open("rb") as fh:
        return fh.read(len(PDF_MAGIC)) == PDF_MAGIC


def _free_name(dest: Path, name: str, taken: set[str]) -> Path:
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate, i = dest / name, 2
    while candidate.exists() or candidate.name in taken:
        candidate = dest / f"{stem} ({i}){suffix}"
        i += 1
    return candidate


def import_statements(src: Path, dest: Path, *, dry_run: bool = False) -> ImportResult:
    """Copy new ``Claim Statement*.pdf`` files from ``src`` into ``dest``."""
    result = ImportResult(dest=str(dest), dry_run=dry_run)
    have = {file_hash(p) for p in dest.glob("*.pdf") if p.is_file()} if dest.is_dir() else set()
    taken: set[str] = set()
    for p in sorted(src.glob(STATEMENT_GLOB)):
        if not _is_pdf(p):
            result.skipped.append(p.name)
            continue
        h = file_hash(p)
        if h in have:
            result.duplicate.append(p.name)
            continue
        target = _free_name(dest, p.name, taken)
        taken.add(target.name)
        have.add(h)
        result.imported.append(target.name)
        if not dry_run:
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
    return result
