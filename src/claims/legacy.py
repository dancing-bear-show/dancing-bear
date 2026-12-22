"""``claims round from-legacy``: write a round's round.yaml from rows.csv or its xlsx.

round.yaml becomes the round's source of truth. The text is validated with the
same loader reconcile and build-round use before it is written, so an unusable
round.yaml is never left behind.

rows.csv names receipts by intake file. Those are archived into the round folder
as ``Receipts/<provider>/<person receipts_dir>/receipt-<date><suffix>.pdf`` (the
old builder's layout; ``@name`` suffix -> ``receipt-<name>.pdf``) and round.yaml
points at the copies. Every destination is checked before anything is copied: a
different file already there is an error, an identical one is reused. With
``move`` the originals that were used are deleted only after every copy matched
byte for byte and round.yaml was written; nothing else in the intake is touched.
"""

from __future__ import annotations

import csv
import filecmp
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError, UsageError
from core.fileutil import atomic_write_text

from .config_types import ClaimsConfig, Round
from .receipts import (
    CSV_COLUMNS,
    ROWS_CSV,
    is_summary_row,
    iso_date,
    norm_header,
    person_key,
    round_xlsx,
    row_cell,
    row_invoice,
)
from .round import dump_round, parse_amount, parse_round_file, read_round_text, round_file_path

XLSX_COLUMNS = ("date", "person", "category", "provider", "amount", "file")


@dataclass
class LegacyResult:
    round: int
    path: str
    source: str
    receipts: int
    signed: str
    warnings: list[str] = field(default_factory=list)
    archived: int = 0
    reused: int = 0
    moved: int = 0


@dataclass(frozen=True)
class _Archive:
    src: Path
    rel: str


def _row(**fields: Any) -> dict[str, Any]:
    """A round.yaml receipt entry in round.yaml key order; text cells stripped."""
    fields["category"] = str(fields["category"] or "").strip()
    fields["provider"] = str(fields["provider"] or "").strip()
    keys = ("date", "person", "category", "provider", "invoice", "amount", "file")
    return {k: fields[k] for k in keys}


def _xlsx_amount(value: Any, where: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{where}: amount is not a number")
    return parse_amount(Path(where), "amount", str(value))


def _xlsx_rows(path: Path, cfg: ClaimsConfig) -> list[dict[str, Any]]:
    import openpyxl  # lazy

    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb["Receipts"] if "Receipts" in wb.sheetnames else wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        col = {norm_header(h): i for i, h in enumerate(next(it, ()))}
        missing = [c for c in XLSX_COLUMNS if c not in col]
        if missing:
            raise ConfigError(f"{path}: missing column(s): {', '.join(missing)}")
        return [
            _xlsx_row(row, col, f"{path}:row {i}", cfg)
            for i, row in enumerate(it, start=2)
            if row_cell(row, col, "date") not in (None, "") and not is_summary_row(row)
        ]
    finally:
        wb.close()


def _xlsx_row(row: tuple, col: dict[str, int], where: str, cfg: ClaimsConfig) -> dict[str, Any]:
    file = str(row_cell(row, col, "file") or "").strip()
    if not file:
        raise ConfigError(f"{where}: File is empty")
    return _row(
        date=date.fromisoformat(iso_date(row_cell(row, col, "date"), where)),
        person=person_key(row_cell(row, col, "person"), cfg, where),
        category=row_cell(row, col, "category"),
        provider=row_cell(row, col, "provider"),
        invoice=row_invoice(row, col),
        amount=_xlsx_amount(row_cell(row, col, "amount"), where),
        file=file,
    )


def _archive_rel(r: dict[str, str], person: str, cfg: ClaimsConfig, where: str) -> str:
    """Round-relative archive path for one rows.csv receipt (the old builder's layout)."""
    provider = (r["provider"] or "").strip()
    if not provider or provider in (".", "..") or "/" in provider or "\\" in provider:
        raise ConfigError(f"{where}: provider is not usable as a folder name")
    suffix = (r.get("suffix") or "").strip()
    if "/" in suffix or "\\" in suffix:
        raise ConfigError(f"{where}: suffix is not usable in a file name")
    day = iso_date(r["date"], where)
    name = f"receipt-{suffix[1:]}.pdf" if suffix.startswith("@") else f"receipt-{day}{suffix}.pdf"
    return f"Receipts/{provider}/{cfg.people[person].receipts_folder}/{name}"


def _csv_rows(
    path: Path, cfg: ClaimsConfig, intake: Path | None
) -> tuple[list[dict[str, Any]], list[_Archive]]:
    if intake is None:
        raise UsageError(
            f"{path.name} names receipts by intake file: pass --intake DIR (the folder holding them)"
        )
    out, archive = [], []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in (*CSV_COLUMNS, "source") if c not in (reader.fieldnames or [])]
        if missing:
            raise ConfigError(f"{path}: missing column(s): {', '.join(missing)}")
        for i, r in enumerate(reader, start=2):
            where = f"{path}:{i}"
            source = (r["source"] or "").strip()
            if not source:
                raise ConfigError(f"{where}: source is empty")
            person = person_key(r["person"], cfg, where)
            src = (intake / source).resolve()
            if intake.resolve() not in src.parents:
                raise ConfigError(f"{where}: source resolves outside the --intake folder")
            archive.append(_Archive(src, _archive_rel(r, person, cfg, where)))
            out.append(
                _row(
                    date=date.fromisoformat(iso_date(r["date"], where)),
                    person=person,
                    category=r["category"],
                    provider=r["provider"],
                    invoice=(r["invoice"] or "").strip(),
                    amount=parse_amount(Path(where), "amount", r["amount"] or ""),
                    file=str(src),
                )
            )
    return out, archive


def _source_rows(
    rnd: Round, cfg: ClaimsConfig, intake: Path | None
) -> tuple[Path, list[dict[str, Any]], list[_Archive]]:
    csv_path = rnd.dir / ROWS_CSV
    if csv_path.is_file():
        return (csv_path, *_csv_rows(csv_path, cfg, intake))
    xlsx = round_xlsx(rnd) if rnd.dir.is_dir() else None
    if xlsx is None:
        raise ConfigError(f"round {rnd.number}: no {ROWS_CSV} or xlsx in {rnd.dir}")
    return xlsx, _xlsx_rows(xlsx, cfg), []


def _plan_copies(rnd: Round, archive: list[_Archive]) -> tuple[dict[Path, Path], int]:
    """dst -> src for every copy still needed, and the count of identical files reused.

    Refuses before anything is copied when a destination holds a different file or
    two receipts would need different sources at one destination.
    """
    wanted: dict[Path, Path] = {}
    for a in archive:
        dst = rnd.dir / a.rel
        if wanted.setdefault(dst, a.src) != a.src:
            raise ConfigError(f"{a.rel}: two different intake files map to this archive name")
    todo: dict[Path, Path] = {}
    reused = 0
    for dst, src in wanted.items():
        if not dst.exists():
            todo[dst] = src
        elif dst.is_file() and not dst.is_symlink() and filecmp.cmp(src, dst, shallow=False):
            reused += 1
        else:
            raise ConfigError(f"{dst.relative_to(rnd.dir)} already exists with different content")
    return todo, reused


def _copy_in(todo: dict[Path, Path]) -> None:
    """Copy each intake file to its archive path (temp file + rename), then verify it."""
    for dst, src in todo.items():
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".receipt-", suffix=".tmp")
        os.close(fd)
        try:
            shutil.copyfile(src, tmp)
            os.chmod(tmp, 0o600)
            os.replace(tmp, dst)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if not filecmp.cmp(src, dst, shallow=False):
            raise ConfigError(f"{dst.name}: copy does not match its intake file")


def _remove_originals(archive: list[_Archive], rnd: Round) -> int:
    """Delete each used intake file whose archived copy matches it byte for byte."""
    moved = 0
    for src in dict.fromkeys(a.src for a in archive):
        dsts = [rnd.dir / a.rel for a in archive if a.src == src]
        if src.is_file() and all(filecmp.cmp(src, d, shallow=False) for d in dsts):
            src.unlink()
            moved += 1
    return moved


def _signed(rnd: Round, signed: date | None) -> date:
    when = signed or rnd.mailed
    if when is None:
        raise UsageError(f"round {rnd.number} has no mailed date: pass --signed YYYY-MM-DD")
    return when


def from_legacy(
    cfg: ClaimsConfig,
    number: int,
    *,
    intake: Path | None = None,
    signed: date | None = None,
    force: bool = False,
    move: bool = False,
) -> LegacyResult:
    """Write ``<round dir>/round.yaml`` (0600, atomically) from the round's legacy input.

    rows.csv receipts are archived into the round folder first (see the module
    docstring); ``move`` then deletes the intake originals that were used.
    """
    rnd = cfg.rounds.get(number)
    if rnd is None:
        raise ConfigError(f"round {number} is not configured", hint="add it under rounds:")
    target = round_file_path(rnd)
    if target.exists() and not force:
        raise UsageError(f"{target} exists; pass --force to overwrite it")
    if move and intake is None:
        raise UsageError("--move needs --intake (the folder the receipts move out of)")
    when = _signed(rnd, signed)
    source, rows, archive = _source_rows(rnd, cfg, intake)
    # Validate against the intake files before copying anything.
    parse_round_file(read_round_text(dump_round(number, when, rows), target), target, rnd, cfg)
    todo, reused = _plan_copies(rnd, archive)
    _copy_in(todo)
    if archive:  # rows.csv path: one archive entry per row; xlsx rows keep their own file
        for row, a in zip(rows, archive, strict=True):
            row["file"] = a.rel
    text = dump_round(number, when, rows)
    rf = parse_round_file(read_round_text(text, target), target, rnd, cfg)
    atomic_write_text(
        target, text, refuse_symlink=True, new_file_mode=0o600, keep_existing_mode=False
    )
    return LegacyResult(
        round=number,
        path=str(target),
        source=str(source),
        receipts=len(rf.receipts),
        signed=when.isoformat(),
        warnings=rf.warnings,
        archived=len(todo),
        reused=reused,
        moved=_remove_originals(archive, rnd) if move else 0,
    )
