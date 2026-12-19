"""``claims round from-legacy``: write a round's round.yaml from rows.csv or its xlsx.

The legacy inputs stay where they are; round.yaml becomes the round's source of
truth. The text is validated with the same loader reconcile and build-round use
before it is written, so an unusable round.yaml is never left behind.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError, UsageError
from core.fileutil import atomic_write_text

from .config import ClaimsConfig, Round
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


def _csv_rows(path: Path, cfg: ClaimsConfig, intake: Path | None) -> list[dict[str, Any]]:
    if intake is None:
        raise UsageError(
            f"{path.name} names receipts by intake file: pass --intake DIR (the folder holding them)"
        )
    out = []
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
            out.append(
                _row(
                    date=date.fromisoformat(iso_date(r["date"], where)),
                    person=person_key(r["person"], cfg, where),
                    category=r["category"],
                    provider=r["provider"],
                    invoice=(r["invoice"] or "").strip(),
                    amount=parse_amount(Path(where), "amount", r["amount"] or ""),
                    file=str((intake / source).resolve()),
                )
            )
    return out


def _source_rows(
    rnd: Round, cfg: ClaimsConfig, intake: Path | None
) -> tuple[Path, list[dict[str, Any]]]:
    csv_path = rnd.dir / ROWS_CSV
    if csv_path.is_file():
        return csv_path, _csv_rows(csv_path, cfg, intake)
    xlsx = round_xlsx(rnd) if rnd.dir.is_dir() else None
    if xlsx is None:
        raise ConfigError(f"round {rnd.number}: no {ROWS_CSV} or xlsx in {rnd.dir}")
    return xlsx, _xlsx_rows(xlsx, cfg)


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
) -> LegacyResult:
    """Write ``<round dir>/round.yaml`` (0600, atomically) from the round's legacy input."""
    rnd = cfg.rounds.get(number)
    if rnd is None:
        raise ConfigError(f"round {number} is not configured", hint="add it under rounds:")
    target = round_file_path(rnd)
    if target.exists() and not force:
        raise UsageError(f"{target} exists; pass --force to overwrite it")
    when = _signed(rnd, signed)
    source, rows = _source_rows(rnd, cfg, intake)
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
    )
