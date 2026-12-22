"""Load submitted receipts from each round's ``round.yaml``, ``rows.csv`` or legacy xlsx."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError

from .config_types import OTHER_GROUP, ClaimsConfig, Round
from .round import ROUND_FILE, load_round_file
from .statements import StatementLine, classify

ROWS_CSV = "rows.csv"
CSV_COLUMNS = ("date", "person", "category", "provider", "invoice", "amount")
RE_NOTES_INVOICE = re.compile(r"\b(?:invoice|inv)\b\s*#?\s*(\d[\w-]*)", re.I)
RE_HEADER_UNIT = re.compile(r"\s*\(\$\)\s*$")
RE_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# A paid figure under this counts as nothing paid.
ZERO = 0.005


@dataclass
class Receipt:
    round: int
    date: str
    person: str
    category: str
    provider: str
    invoice: str
    amount: float
    group: str = OTHER_GROUP
    resub_in: int | None = None
    # Set after matching: the round whose copy of this invoice reached a
    # statement, when this copy did not (see mark_paid_copies).
    paid_via: int | None = None
    # Filled by matching: the statement lines, the pass that matched (a
    # match.MatchKind value), and the human-readable explanation.
    lines: list[StatementLine] | None = None
    kind: str = ""
    how: str = ""


@dataclass
class ReceiptSet:
    receipts: list[Receipt] = field(default_factory=list)
    empty_rounds: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def person_key(cell: Any, cfg: ClaimsConfig, where: str) -> str:
    """Map a person cell to a configured key.

    A key matches the whole cell, or a cell that starts with the key followed
    by a non-word character ("Pat Example" -> "Pat"). Longest key wins, so a
    "Jo" key never captures "Joan".
    """
    s = str(cell or "").strip()
    for key in sorted(cfg.people, key=len, reverse=True):
        if s == key or (s.startswith(key) and not s[len(key)].isalnum()):
            return key
    raise ConfigError(
        f"{where}: unknown person {s!r}", hint="add them under people: in claims.yaml"
    )


def receipt_group(category: str, provider: str, cfg: ClaimsConfig) -> str:
    """Group by category first; provider only when the category names no group."""
    g = classify(category, cfg.groups, statement=False)
    return g if g != OTHER_GROUP else classify(provider, cfg.groups, statement=False)


def _amount(value: Any, where: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: amount {value!r} is not a number") from exc


def iso_date(value: Any, where: str) -> str:
    """A YYYY-MM-DD string from a date/datetime cell or an ISO string; ConfigError otherwise."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    # The whole string, and only YYYY-MM-DD: fromisoformat alone also takes
    # 20260307 and 2026-W10-6, and a slice would let trailing text through.
    bad = f"{where}: date {value!r} is not YYYY-MM-DD"
    if not RE_ISO_DATE.fullmatch(text):
        raise ConfigError(bad)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:  # out-of-range month or day
        raise ConfigError(bad) from exc


def _load_csv(path: Path, rnd: Round, cfg: ClaimsConfig) -> list[Receipt]:
    out = []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in CSV_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ConfigError(f"{path}: missing column(s): {', '.join(missing)}")
        for i, r in enumerate(reader, start=2):
            where = f"{path}:{i}"
            out.append(
                Receipt(
                    round=rnd.number,
                    date=iso_date(r["date"], where),
                    person=person_key(r["person"], cfg, where),
                    category=r["category"],
                    provider=r["provider"],
                    invoice=(r["invoice"] or "").strip(),
                    amount=_amount(r["amount"], where),
                )
            )
    return out


def norm_header(cell: Any) -> str:
    return RE_HEADER_UNIT.sub("", str(cell or "").strip().lower())


def row_invoice(row: tuple, col: dict[str, int]) -> str:
    inv = row_cell(row, col, "invoice") if "invoice" in col else ""
    if not inv and "notes" in col:
        m = RE_NOTES_INVOICE.search(str(row_cell(row, col, "notes") or ""))
        inv = m.group(1) if m else ""
    return str(inv or "").strip()


def row_cell(row: tuple, col: dict[str, int], name: str) -> Any:
    i = col[name]
    return row[i] if i < len(row) else None


SUMMARY_MARKER = "total"


def is_summary_row(row: tuple) -> bool:
    """A sheet's summary row: some cell reads TOTAL (any case, any column)."""
    return any(isinstance(c, str) and c.strip().lower() == SUMMARY_MARKER for c in row)


@dataclass
class _XlsxRows:
    receipts: list[Receipt] = field(default_factory=list)
    skipped: int = 0  # non-empty rows without a date (totals, notes)


def _xlsx_row(
    row: tuple, col: dict[str, int], where: str, rnd: Round, cfg: ClaimsConfig
) -> Receipt:
    amount = row_cell(row, col, "amount")
    if isinstance(amount, bool) or not isinstance(amount, int | float):
        raise ConfigError(f"{where}: row has a date but amount {amount!r} is not a number")
    return Receipt(
        round=rnd.number,
        date=iso_date(row_cell(row, col, "date"), where),
        person=person_key(row_cell(row, col, "person"), cfg, where),
        category=str(row_cell(row, col, "category") or ""),
        provider=str(row_cell(row, col, "provider") or ""),
        invoice=row_invoice(row, col),
        amount=float(amount),
    )


def _read_xlsx(ws: Any, path: Path, rnd: Round, cfg: ClaimsConfig) -> _XlsxRows:
    it = ws.iter_rows(values_only=True)
    col = {norm_header(h): i for i, h in enumerate(next(it, ()))}
    missing = [c for c in ("date", "person", "category", "provider", "amount") if c not in col]
    if missing:
        raise ConfigError(f"{path}: missing column(s): {', '.join(missing)}")
    out = _XlsxRows()
    for i, row in enumerate(it, start=2):
        if row_cell(row, col, "date") in (None, ""):
            out.skipped += not is_summary_row(row) and any(c not in (None, "") for c in row)
            continue
        out.receipts.append(_xlsx_row(row, col, f"{path}:row {i}", rnd, cfg))
    return out


def _load_xlsx(path: Path, rnd: Round, cfg: ClaimsConfig, warnings: list[str]) -> list[Receipt]:
    import openpyxl  # lazy: only legacy rounds need it

    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        rows = _read_xlsx(wb.worksheets[0], path, rnd, cfg)
    finally:
        wb.close()
    if rows.skipped:
        warnings.append(f"{path}: skipped {rows.skipped} non-empty row(s) with no date")
    return rows.receipts


def round_xlsx(rnd: Round) -> Path | None:
    if rnd.xlsx:
        p = rnd.dir / rnd.xlsx
        if not p.is_file():
            raise ConfigError(f"round {rnd.number}: xlsx not found: {p}")
        return p
    found = sorted(p for p in rnd.dir.glob("*.xlsx") if not p.name.startswith("~$"))
    if len(found) > 1:
        names = ", ".join(p.name for p in found)
        raise ConfigError(
            f"round {rnd.number}: several xlsx files ({names}); set rounds.{rnd.number}.xlsx"
        )
    return found[0] if found else None


def _from_round_file(rnd: Round, cfg: ClaimsConfig, warnings: list[str]) -> list[Receipt]:
    rf = load_round_file(rnd, cfg, check_files=False)
    warnings.extend(rf.warnings)
    return [
        Receipt(
            round=rnd.number,
            date=r.date.isoformat(),
            person=r.person,
            category=r.category,
            provider=r.provider,
            invoice=r.invoice,
            amount=float(r.amount),
        )
        for r in rf.receipts
    ]


def load_round(rnd: Round, cfg: ClaimsConfig, warnings: list[str]) -> list[Receipt]:
    """round.yaml wins; then rows.csv; then the round's legacy xlsx; otherwise nothing."""
    if (rnd.dir / ROUND_FILE).is_file():
        return _from_round_file(rnd, cfg, warnings)
    csv_path = rnd.dir / ROWS_CSV
    if csv_path.is_file():
        return _load_csv(csv_path, rnd, cfg)
    if not rnd.dir.is_dir():
        return []
    xlsx = round_xlsx(rnd)
    return _load_xlsx(xlsx, rnd, cfg, warnings) if xlsx else []


def _resub_key(r: Receipt) -> tuple[str, str, float]:
    # Amount, not provider: provider text differs between legacy xlsx and
    # rows.csv for the same clinic, while a resubmitted receipt keeps its amount.
    return r.invoice, r.person, round(r.amount, 2)


def mark_resubmissions(rows: list[Receipt]) -> None:
    """Flag a receipt whose invoice+person+amount appears again in a later round."""
    rounds_of: dict[tuple[str, str, float], list[int]] = defaultdict(list)
    for r in rows:
        if r.invoice:
            rounds_of[_resub_key(r)].append(r.round)
    for r in rows:
        if r.invoice:
            latest = max(rounds_of[_resub_key(r)])
            r.resub_in = latest if latest > r.round else None


def mark_paid_copies(rows: list[Receipt]) -> None:
    """After matching, point each unmatched copy of a paid invoice at the paid round.

    Matching walks receipts in round order, so when the insurer pays an
    original late, the original takes the statement line and its later
    resubmission is left unmatched. Without this mark that copy would be
    expected against the cap a second time and, once the resubmit window
    passes, reported missing. A copy already superseded by a later round
    (``resub_in``) keeps that status. Only a copy whose lines paid something
    counts: a denied copy leaves its resubmission to be awaited and chased.
    """
    paid_rounds: dict[tuple[str, str, float], list[int]] = defaultdict(list)
    for r in rows:
        r.paid_via = None
        if r.invoice and r.lines and sum(ln.paid for ln in r.lines) >= ZERO:
            paid_rounds[_resub_key(r)].append(r.round)
    for r in rows:
        if r.invoice and not r.lines and r.resub_in is None:
            paid = paid_rounds.get(_resub_key(r))
            r.paid_via = min(paid) if paid else None


def load_receipts(cfg: ClaimsConfig) -> ReceiptSet:
    result = ReceiptSet()
    for rnd in cfg.rounds.values():
        rows = load_round(rnd, cfg, result.warnings)
        if not rows:
            result.empty_rounds.append(rnd.number)
        result.receipts.extend(rows)
    for r in result.receipts:
        r.group = receipt_group(r.category, r.provider, cfg)
    mark_resubmissions(result.receipts)
    return result
