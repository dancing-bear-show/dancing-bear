"""Write a :class:`Reconciliation` to the claims-tracker workbook (openpyxl, lazy)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .report import Reconciliation

WORKBOOK_NAME = "claims-tracker.xlsx"
HEADER_FONT_COLOR = "FFFFFF"
HEADER_FILL = "35506B"
MONEY = '"$"#,##0.00'
MAX_WIDTH = 60
WRONG_PERSON_KEY = "wrong person"
# Row fill by status prefix; WRONG_PERSON_KEY is matched anywhere in the cell.
FILLS = {
    "Paid": "E2F0D9",
    "Paid (reduced)": "FFF2CC",
    "NOT PAID": "F8CBAD",
    "MISSING": "F8CBAD",
    WRONG_PERSON_KEY: "F4B183",
    "Awaiting": "DDEBF7",
    "Not mailed": "EDEDED",
    "OVER CAP": "F8CBAD",
    "near cap": "FFF2CC",
}


@dataclass
class SheetSpec:
    title: str
    headers: list[str]
    rows: list[list[Any]]
    money_cols: tuple[int, ...] = ()
    widths: dict[str, int] = field(default_factory=dict)
    status_col: int | None = None


def _fill_key(value: str) -> str | None:
    if WRONG_PERSON_KEY in value:
        return WRONG_PERSON_KEY
    # Longest prefix first so "Paid (reduced)" is not coloured as "Paid".
    return next((k for k in sorted(FILLS, key=len, reverse=True) if value.startswith(k)), None)


def _width(header: str, rows: Sequence[Sequence[Any]], i: int, widths: dict[str, int]) -> int:
    if header in widths:
        return widths[header]
    longest = max([len(header)] + [len(str(r[i] if r[i] is not None else "")) for r in rows])
    return min(longest + 2, MAX_WIDTH)


def _style_header(ws: Any) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill

    for c in ws[1]:
        c.font = Font(bold=True, color=HEADER_FONT_COLOR)
        c.fill = PatternFill("solid", fgColor=HEADER_FILL)
        c.alignment = Alignment(vertical="center")


def _money(ws: Any, cols: tuple[int, ...]) -> None:
    for ci in cols:
        for (cell,) in ws.iter_rows(min_row=2, min_col=ci, max_col=ci):
            # Read by openpyxl on save; vulture cannot see that.
            cell.number_format = MONEY  # noqa


def _status_fills(ws: Any, status_col: int) -> None:
    from openpyxl.styles import PatternFill

    for row in ws.iter_rows(min_row=2):
        key = _fill_key(str(row[status_col - 1].value or ""))
        if key is None:
            continue
        for c in row:
            c.fill = PatternFill("solid", fgColor=FILLS[key])


def _write_sheet(wb: Any, spec: SheetSpec) -> None:
    from openpyxl.utils import get_column_letter

    ws = wb.create_sheet(spec.title)
    ws.append(spec.headers)
    _style_header(ws)
    for r in spec.rows:
        ws.append(r)
    _money(ws, spec.money_cols)
    if spec.status_col:
        _status_fills(ws, spec.status_col)
    for i, h in enumerate(spec.headers):
        ws.column_dimensions[get_column_letter(i + 1)].width = _width(h, spec.rows, i, spec.widths)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def sheet_specs(rec: Reconciliation) -> list[SheetSpec]:
    pct = f"{rec.coverage_pct:g}%"
    return [
        SheetSpec(
            "Summary",
            [
                "Round",
                "Mailed",
                "Received",
                "Receipts",
                "Claimed",
                "Paid",
                "Shortfall on processed",
                "Not on a statement",
                "Filed under wrong person",
                "Status counts",
                "Note",
            ],
            [
                [
                    s.round,
                    s.mailed,
                    s.received,
                    s.receipts,
                    s.claimed,
                    s.paid,
                    s.shortfall,
                    s.not_on_statement,
                    s.wrong_person,
                    ", ".join(f"{k}: {v}" for k, v in s.status_counts.items()),
                    s.note,
                ]
                for s in rec.summary
            ],
            money_cols=(5, 6, 7),
        ),
        SheetSpec(
            "Follow-ups",
            ["Action", "Date", "Person", "Provider", "Invoice / claim", "Amount", "Why"],
            [[f.action, f.date, f.person, f.item, f.ref, f.amount, f.why] for f in rec.followups],
            money_cols=(6,),
        ),
        SheetSpec(
            "Receipts",
            [
                "Date",
                "Person",
                "Category",
                "Provider",
                "Invoice",
                "Claimed",
                "Round",
                "Status",
                "Eligible",
                "Paid",
                f"Not paid (vs {pct})",
                "Why",
                "Claim #",
                "Statement",
            ],
            [
                [
                    r.date,
                    r.person,
                    r.group,
                    r.provider,
                    r.invoice,
                    r.amount,
                    r.round,
                    r.status,
                    r.eligible,
                    r.paid,
                    r.short,
                    r.why,
                    r.claims,
                    r.statements,
                ]
                for r in rec.receipts
            ],
            money_cols=(6, 9, 10, 11),
            widths={"Why": 50},
            status_col=8,
        ),
        SheetSpec(
            f"Caps {rec.year}",
            [
                "Person",
                "Category",
                "Cap (paid $)",
                "Paid so far",
                "Expected on mailed, unprocessed",
                "Left (paid $)",
                "Left (receipt $)",
                "Waiting to be claimed (paid $)",
                "Flag",
            ],
            [
                [
                    c.person,
                    c.group,
                    c.cap,
                    c.paid,
                    c.expected,
                    c.left,
                    c.headroom,
                    c.waiting,
                    c.flag,
                ]
                for c in rec.caps
            ],
            money_cols=(3, 4, 5, 6, 7, 8),
            status_col=9,
        ),
        SheetSpec(
            "Direct-billed & other",
            [
                "Date",
                "Person",
                "Service",
                "Claimed",
                "Eligible",
                "Paid",
                "Paid to",
                "Claim #",
                "Why",
            ],
            [
                [u.date, u.person, u.desc, u.claimed, u.eligible, u.paid, u.paid_to, u.claim, u.why]
                for u in rec.unmatched
            ],
            money_cols=(4, 5, 6),
        ),
        SheetSpec(
            "Note codes",
            ["Code", "Meaning"],
            [[k, v] for k, v in rec.notes.items()],
            widths={"Meaning": 110},
        ),
    ]


def write_workbook(rec: Reconciliation, path: Path) -> Path:
    import openpyxl  # lazy

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for spec in sheet_specs(rec):
        _write_sheet(wb, spec)
    caps = wb[f"Caps {rec.year}"]
    caps.append([])
    caps.append(
        [
            f"Caps are on PAID dollars at {rec.coverage_pct:g}%. Paid so far comes from every statement line "
            f"in the coverage window, direct-billed included. Built {rec.as_of} from {rec.statement_lines} "
            "statement lines."
        ]
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    # Same-directory temp file + os.replace: an interrupted save never leaves
    # a truncated workbook where the last good one was.
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path
