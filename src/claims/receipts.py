"""Load submitted receipts from each round's ``rows.csv`` or legacy xlsx."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError

from .config import OTHER_GROUP, ClaimsConfig, Round
from .statements import StatementLine, classify

ROWS_CSV = "rows.csv"
CSV_COLUMNS = ("date", "person", "category", "provider", "invoice", "amount")
RE_NOTES_INVOICE = re.compile(r"\b(?:invoice|inv)\b\s*#?\s*(\d[\w-]*)", re.I)
RE_HEADER_UNIT = re.compile(r"\s*\(\$\)\s*$")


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
    # Filled by matching: the statement lines, the pass that matched (a
    # match.MatchKind value), and the human-readable explanation.
    lines: list[StatementLine] | None = None
    kind: str = ""
    how: str = ""


@dataclass
class ReceiptSet:
    receipts: list[Receipt] = field(default_factory=list)
    empty_rounds: list[int] = field(default_factory=list)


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
                    date=r["date"].strip(),
                    person=person_key(r["person"], cfg, where),
                    category=r["category"],
                    provider=r["provider"],
                    invoice=(r["invoice"] or "").strip(),
                    amount=_amount(r["amount"], where),
                )
            )
    return out


def _norm_header(cell: Any) -> str:
    return RE_HEADER_UNIT.sub("", str(cell or "").strip().lower())


def _cell_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _invoice(row: tuple, col: dict[str, int]) -> str:
    inv = row[col["invoice"]] if "invoice" in col else ""
    if not inv and "notes" in col:
        m = RE_NOTES_INVOICE.search(str(row[col["notes"]] or ""))
        inv = m.group(1) if m else ""
    return str(inv or "").strip()


def _load_xlsx(path: Path, rnd: Round, cfg: ClaimsConfig) -> list[Receipt]:
    import openpyxl  # lazy: only legacy rounds need it

    ws = openpyxl.load_workbook(path, data_only=True, read_only=True).worksheets[0]
    it = ws.iter_rows(values_only=True)
    col = {_norm_header(h): i for i, h in enumerate(next(it, ()))}
    missing = [c for c in ("date", "person", "category", "provider", "amount") if c not in col]
    if missing:
        raise ConfigError(f"{path}: missing column(s): {', '.join(missing)}")
    out = []
    for i, row in enumerate(it, start=2):
        amount = row[col["amount"]] if len(row) > col["amount"] else None
        if not row or not row[0] or isinstance(amount, bool) or not isinstance(amount, int | float):
            continue
        out.append(
            Receipt(
                round=rnd.number,
                date=_cell_date(row[col["date"]]),
                person=person_key(row[col["person"]], cfg, f"{path}:{i}"),
                category=str(row[col["category"]] or ""),
                provider=str(row[col["provider"]] or ""),
                invoice=_invoice(row, col),
                amount=float(amount),
            )
        )
    return out


def _round_xlsx(rnd: Round) -> Path | None:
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


def load_round(rnd: Round, cfg: ClaimsConfig) -> list[Receipt]:
    """rows.csv wins; otherwise the round's legacy xlsx; otherwise nothing."""
    csv_path = rnd.dir / ROWS_CSV
    if csv_path.is_file():
        return _load_csv(csv_path, rnd, cfg)
    if not rnd.dir.is_dir():
        return []
    xlsx = _round_xlsx(rnd)
    return _load_xlsx(xlsx, rnd, cfg) if xlsx else []


def _mark_resubmissions(rows: list[Receipt]) -> None:
    """Flag a receipt whose invoice+person appears again in a later round."""
    rounds_of: dict[tuple[str, str], list[int]] = defaultdict(list)
    for r in rows:
        if r.invoice:
            rounds_of[(r.invoice, r.person)].append(r.round)
    for r in rows:
        if r.invoice:
            latest = max(rounds_of[(r.invoice, r.person)])
            r.resub_in = latest if latest > r.round else None


def load_receipts(cfg: ClaimsConfig) -> ReceiptSet:
    result = ReceiptSet()
    for rnd in cfg.rounds.values():
        rows = load_round(rnd, cfg)
        if not rows:
            result.empty_rounds.append(rnd.number)
        result.receipts.extend(rows)
    for r in result.receipts:
        r.group = receipt_group(r.category, r.provider, cfg)
    _mark_resubmissions(result.receipts)
    return result
