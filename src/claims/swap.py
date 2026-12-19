"""Stage a round build in a private sibling folder, then swap it into the round dir.

The round dir holds the user's receipts and round.yaml, so only files named in
``build-manifest.json`` (the previous build's outputs) are ever removed or
replaced. A swap zips the previous outputs into
``<round dir>-as-of-<YYYY-MM-DD-HHMM>.zip`` beside the round dir first, then
removes them, moves the new outputs in with ``os.replace`` and writes the new
manifest last.
"""

from __future__ import annotations

import json
import os
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from core.cli_errors import ConfigError
from core.fileutil import atomic_write_json

MANIFEST = "build-manifest.json"
MANIFEST_VERSION = 1
PRIVATE_FILE = 0o600


def _plain_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and name not in ("", ".", "..")
        and os.path.basename(name) == name
        and "\\" not in name
    )


def read_manifest(round_dir: Path, protected: set[str]) -> list[str]:
    """File names of the last build; refuses an entry that could reach user files."""
    path = round_dir / MANIFEST
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{path}: unreadable manifest: {type(exc).__name__}") from exc
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        raise ConfigError(f"{path}: expected a 'files' list")
    for i, name in enumerate(files):
        if not _plain_name(name) or name in protected:
            raise ConfigError(
                f"{path}: files[{i}] is not a generated file name; fix or remove the manifest"
            )
    return list(files)


def check_targets(
    round_dir: Path, names: list[str], previous: list[str], protected: set[str]
) -> None:
    """Refuse output names that would replace a file the last build did not write."""
    old = set(previous)
    for name in names:
        if name in protected:
            raise ConfigError(f"output name {name!r} is reserved in the round folder")
        if os.path.lexists(round_dir / name) and name not in old:
            raise ConfigError(
                f"{round_dir / name} exists and is not from a previous build; move it or rename the output"
            )


def make_staging(round_dir: Path) -> Path:
    """A fresh 0700 sibling of the round dir (same filesystem, so os.replace is a rename)."""
    return Path(tempfile.mkdtemp(prefix=f".{round_dir.name}.build-", dir=round_dir.parent))


def _archive_path(round_dir: Path, now: datetime) -> tuple[Path, int]:
    """Create the archive file exclusively (0600); never reuse an existing name."""
    stem = f"{round_dir.name}-as-of-{now:%Y-%m-%d-%H%M}"
    for n in range(1, 1000):
        path = round_dir.parent / (f"{stem}.zip" if n == 1 else f"{stem}-{n}.zip")
        try:
            return path, os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE)
        except FileExistsError:
            continue
    raise ConfigError(f"too many archives named {stem}*.zip in {round_dir.parent}")


def _archive(round_dir: Path, names: list[str], now: datetime) -> Path:
    path, fd = _archive_path(round_dir, now)
    try:
        with os.fdopen(fd, "wb") as fh, zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in names:
                zf.write(round_dir / name, arcname=name)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def swap_in(
    round_dir: Path,
    staging: Path,
    names: list[str],
    previous: list[str],
    number: int,
    now: datetime,
) -> Path | None:
    """Archive and remove the previous outputs, move the new ones in, write the manifest.

    Returns the archive path, or None when no previous output was present.

    Not atomic across files: a crash after the first removal leaves a partial set
    (recover from the archive), so the round folder is unchanged only on failures
    before the swap starts.
    """
    present = [n for n in previous if os.path.lexists(round_dir / n)]
    regular = [n for n in present if (round_dir / n).is_file() and not (round_dir / n).is_symlink()]
    archive = _archive(round_dir, regular, now) if regular else None
    for name in present:
        os.remove(round_dir / name)
    for name in names:
        os.replace(staging / name, round_dir / name)
    atomic_write_json(
        round_dir / MANIFEST,
        {
            "version": MANIFEST_VERSION,
            "round": number,
            "built_at": now.isoformat(timespec="seconds"),
            "files": names,
        },
    )
    return archive
